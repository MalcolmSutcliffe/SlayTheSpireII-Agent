"""The training data for the network distilled from the MCTS: one sample per search of a self-play fight.

Recording is on when the environment has STS2_DISTILL_DIR (python -m agents.selfplay.suite passes it on to its workers): each run writes
DIR/<seed>.npz when it ends. A sample is the root of the search:
  - the state (encode.encode_state: sparse) and its moves (encode.encode_action), with each move's visits and mean reward (`q`);
  - what the search saw at the root: rollouts, wins, the HP the won ones ended with, the mean reward;
  - the fight's scale (the reward is a share of these): HP and max HP at its start, the enemies' HP to remove (outcome_score.expected_total_hp);
  - how the fight really ended (filled in after it): won, HP after, and the fight's kind and act.
load(dir) reads them back as one dict of arrays (the sparse states as a CSR: state_ptr, state_idx, state_val)."""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np

from agents.distill.encode import MAX_ENEMIES, VALUE_CLIP, encode_action, encode_state

ENV = "STS2_DISTILL_DIR"


def directory() -> Path | None:
    d = os.environ.get(ENV)
    return Path(d) if d else None


def sample(cs, mcts, move : dict) -> dict:
    """The search just made on `cs` (its tree still in `mcts`) as a sample; `move` the move it chose."""
    root = mcts._root_node
    kids = [c for c in root.children if c.action is not None]
    idx, val = encode_state(cs)
    return {"idx": idx, "val": val,
            "actions": np.stack([encode_action(cs, c.action) for c in kids]) if kids else np.zeros((0, 6), np.int16),
            "visits": np.array([c.visits for c in kids], np.int32), "q": np.array([c.total_reward / c.visits if c.visits else np.nan for c in kids], np.float32),
            "chosen": next((i for i, c in enumerate(kids) if c.action == move), -1),
            "root": np.array([root.visits, root.wins, root.hp_sum, root.total_reward / max(1, root.visits)], np.float32),
            "scale": np.array([mcts._starting_hp, mcts._starting_max_hp, mcts._expected_total_hp], np.float32)}


def finish(samples : list, won : bool, hp_after : int, kind : str, act : int):
    """How the fight of these samples ended."""
    for s in samples:
        s.setdefault("final", np.array([float(won), hp_after, {"Monster": 0, "Elite": 1, "Boss": 2}.get(kind, 3), act], np.float32))


def save(samples : list, path : Path):
    done = [s for s in samples if "final" in s]
    if not done:
        return
    sizes = [len(s["idx"]) for s in done]
    n_act = [len(s["actions"]) for s in done]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.npz")
    np.savez_compressed(tmp, state_ptr=np.concatenate([[0], np.cumsum(sizes)]).astype(np.int64),
                        state_idx=np.concatenate([s["idx"] for s in done]), state_val=np.concatenate([s["val"] for s in done]).astype(np.float16),
                        act_ptr=np.concatenate([[0], np.cumsum(n_act)]).astype(np.int64), actions=np.concatenate([s["actions"] for s in done]),
                        visits=np.concatenate([s["visits"] for s in done]), q=np.concatenate([s["q"] for s in done]),
                        chosen=np.array([s["chosen"] for s in done], np.int32), root=np.stack([s["root"] for s in done]),
                        scale=np.stack([s["scale"] for s in done]), final=np.stack([s["final"] for s in done]))
    os.replace(tmp, path)


def load(path : str | Path) -> dict:
    """Every run file under `path` as one dict (the pointers shifted to match)."""
    files = sorted(f for f in Path(path).glob("*.npz") if not f.name.endswith(".tmp.npz"))
    parts = [dict(np.load(f)) for f in files]
    if not parts:
        raise FileNotFoundError(f"no samples in {path}")
    out = {k: np.concatenate([p[k] for p in parts]) for k in parts[0] if not k.endswith("_ptr")}
    out["state_val"] = np.clip(np.nan_to_num(out["state_val"].astype(np.float32), posinf=VALUE_CLIP, neginf=-VALUE_CLIP), -VALUE_CLIP, VALUE_CLIP)
    out["actions"][:, 3] = np.minimum(out["actions"][:, 3], MAX_ENEMIES)      # files written before encode_action capped the target
    out["run"] = np.concatenate([np.full(len(p["chosen"]), int(f.stem) if f.stem.isdigit() else i) for i, (f, p) in enumerate(zip(files, parts))])
    for ptr in ("state_ptr", "act_ptr"):
        chunks, base = [], 0
        for i, p in enumerate(parts):
            chunks.append(p[ptr][(1 if i else 0):] + base)
            base += p[ptr][-1]
        out[ptr] = np.concatenate(chunks)
    return out
