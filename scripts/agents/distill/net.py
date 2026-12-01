"""The distilled network, in torch (training) and numpy (inside the search: no torch needed to play).

  state (sparse, encode.encode_state) -> trunk -> h
  h + the fight's scale -> value heads: P(win) (logit), the search's mean reward at the root (`q`), the HP a won fight ends with (/ HP_SCALE)
  h + a move (encode.encode_action) -> the move's logit; a softmax over a state's moves is the policy (the share of the search's visits)

  python -m agents.distill.train ... writes data/distill/models/NAME/{model.npz, meta.json}; NumpyNet.load(NAME) reads it."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from agents.distill.encode import ACTION_FIELDS, ACTIONS, MAX_ENEMIES, N_CARDS, PILES, POTIONS, STATE_DIM, VOCAB

MODELS = Path(__file__).resolve().parents[3] / "data" / "distill" / "models"
HP_SCALE = 80.0
# the sizes of each action field's embedding table (kind, card + none, upgraded, target + none, potion + none, pile + none)
FIELD_SIZES = (len(ACTIONS), N_CARDS + 1, 2, MAX_ENEMIES + 1, len(POTIONS) + 1, len(PILES) + 1)
assert len(FIELD_SIZES) == ACTION_FIELDS


def scale_features(scale : np.ndarray) -> np.ndarray:
    """The fight's start (HP, max HP, the enemies' HP to remove) as inputs: the search's reward is a share of these."""
    scale = np.atleast_2d(scale).astype(np.float32)
    return np.stack([scale[:, 0] / HP_SCALE, scale[:, 1] / HP_SCALE, np.minimum(scale[:, 2], 5000.0) / 200.0], axis=1)


def torch_net(hidden : int = 512, width : int = 256, act_dim : int = 64, dropout : float = 0.0):
    import torch
    from torch import nn

    class DistillNet(nn.Module):
        def __init__(self):
            super().__init__()
            self.cfg = {"hidden": hidden, "width": width, "act_dim": act_dim}
            self.inp = nn.EmbeddingBag(STATE_DIM, hidden, mode="sum")
            self.bias = nn.Parameter(torch.zeros(hidden))
            # the dropout comes last so the layers keep the indices NumpyNet reads (trunk.1, trunk.3); it is off when the net is used
            self.trunk = nn.Sequential(nn.ReLU(), nn.Linear(hidden, width), nn.ReLU(), nn.Linear(width, width), nn.ReLU(), nn.Dropout(dropout))
            self.value = nn.Sequential(nn.Linear(width + 3, 128), nn.ReLU(), nn.Linear(128, 3))
            self.fields = nn.ModuleList(nn.Embedding(n, act_dim) for n in FIELD_SIZES)
            self.policy = nn.Sequential(nn.Linear(width + act_dim, 128), nn.ReLU(), nn.Linear(128, 1))

        def forward(self, idx, val, offsets, scale, actions, act_state):
            """`idx`/`val`/`offsets`: the batch's sparse states; `actions` [M, 6] the moves of all of them, `act_state` [M] the state each belongs to.
            Returns (value [B, 3], logits [M])."""
            h = self.trunk(self.inp(idx, offsets, per_sample_weights=val) + self.bias)
            value = self.value(torch.cat([h, scale], dim=1))
            a = sum(emb(actions[:, i]) for i, emb in enumerate(self.fields))
            logits = self.policy(torch.cat([h[act_state], torch.relu(a)], dim=1)).squeeze(1)
            return value, logits

        def values(self, idx, val, offsets, scale):
            """The value heads alone [B, 3] (no moves): the paired fights' first states (train.py --pairs)."""
            return self.value(torch.cat([self.trunk(self.inp(idx, offsets, per_sample_weights=val) + self.bias), scale], dim=1))

    return DistillNet()


def load_torch(name : str, dropout : float = 0.0):
    """An exported model (MODELS/NAME) back in torch, to train on from where it was (train.py --init)."""
    import torch
    d = MODELS / name
    cfg = json.loads((d / "meta.json").read_text())["cfg"]
    model = torch_net(cfg["hidden"], cfg["width"], cfg["act_dim"], dropout=dropout)
    with np.load(d / "model.npz") as z:
        model.load_state_dict({k: torch.as_tensor(z[k]) for k in z.files})
    return model


def export(model, name : str, meta : dict) -> Path:
    """The torch model's weights as numpy (model.npz) and what it was trained on (meta.json)."""
    out = MODELS / name
    out.mkdir(parents=True, exist_ok=True)
    sd = {k: v.detach().cpu().numpy() for k, v in model.state_dict().items()}
    np.savez(out / "model.npz", **sd)
    (out / "meta.json").write_text(json.dumps({**meta, "cfg": model.cfg, "vocab": VOCAB, "state_dim": STATE_DIM}, indent=1))
    return out


class NumpyNet:
    """The exported network in numpy: value(state) and policy(state, moves), one state at a time (what the search asks for)."""
    def __init__(self, weights : dict, meta : dict):
        if meta.get("vocab") != VOCAB or meta.get("state_dim") != STATE_DIM:
            raise ValueError("the model was trained on another encoding (the card, status, relic or potion lists changed): retrain it")
        self.w, self.meta = weights, meta
        self.trunk = [(weights[f"trunk.{i}.weight"].T, weights[f"trunk.{i}.bias"]) for i in (1, 3)]
        self.value_layers = [(weights[f"value.{i}.weight"].T, weights[f"value.{i}.bias"]) for i in (0, 2)]
        self.policy_layers = [(weights[f"policy.{i}.weight"].T, weights[f"policy.{i}.bias"]) for i in (0, 2)]
        self.fields = [weights[f"fields.{i}.weight"] for i in range(ACTION_FIELDS)]

    @classmethod
    def load(cls, name : str) -> "NumpyNet":
        d = MODELS / name
        with np.load(d / "model.npz") as z:
            weights = {k: z[k].astype(np.float32) for k in z.files}
        return cls(weights, json.loads((d / "meta.json").read_text()))

    def embed(self, idx : np.ndarray, val : np.ndarray) -> np.ndarray:
        x = np.maximum(0.0, val @ self.w["inp.weight"][idx] + self.w["bias"])
        for i, (W, b) in enumerate(self.trunk):
            x = np.maximum(0.0, x @ W + b)
        return x

    def value(self, h : np.ndarray, scale : np.ndarray) -> tuple[float, float, float]:
        """(P(win), the search's mean reward, HP at the end of a won fight)."""
        x = np.concatenate([h, scale_features(scale)[0]])
        (W1, b1), (W2, b2) = self.value_layers
        out = np.maximum(0.0, x @ W1 + b1) @ W2 + b2
        return float(1 / (1 + np.exp(-out[0]))), float(out[1]), float(out[2] * HP_SCALE)

    def policy(self, h : np.ndarray, actions : np.ndarray) -> np.ndarray:
        """The prior over `actions` ([M, 6]): softmax of the logits."""
        a = np.maximum(0.0, sum(self.fields[i][actions[:, i]] for i in range(ACTION_FIELDS)))
        x = np.concatenate([np.broadcast_to(h, (len(actions), len(h))), a], axis=1)
        (W1, b1), (W2, b2) = self.policy_layers
        logits = (np.maximum(0.0, x @ W1 + b1) @ W2 + b2)[:, 0]
        e = np.exp(logits - logits.max())
        return e / e.sum()
