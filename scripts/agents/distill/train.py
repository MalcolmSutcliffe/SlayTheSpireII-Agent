"""Trains the distilled network (net.py) on recorded searches (record.py) on the GPU, and exports it for numpy.

  python -m agents.distill.train --data d0 --out n0 [--epochs 12] [--batch 512]
  python -m agents.distill.train --data d0 d1 d2 d3 p0 --pairs p0 --init n4 --epochs 4 --lr 3e-4 --out n6      (paired fights: pairs.py)

Targets: the policy is the share of the search's visits each root move got; P(win) is how the fight really ended (won); `q` is the search's mean reward at
the root (what the tree's rollouts make of the state); the HP head is the HP a won fight really ended with (won fights only).
Paired fights (--pairs): the cost of a fight's first state as the chooser's preview reads it (P(lose) * HP + P(win) * HP lost), and the difference of the
two decks' costs fitted to the measured difference (`pair`; `abs` fits each cost itself). The report adds the held-out pairs' error of that difference,
against guessing no difference, and its correlation with the measured one.
Held out: the runs whose seed is divisible by 10. The report: policy cross-entropy, how often the net's top move is the search's most visited one
(and the chance of that for a random pick), the win head's log loss and AUC, and q's error."""
from __future__ import annotations

import argparse
import time

import numpy as np

from agents.distill.net import HP_SCALE, export, load_torch, scale_features, torch_net
from agents.distill.record import load
from pathlib import Path

DATA = Path(__file__).resolve().parents[3] / "data" / "distill"
VISIT_MIX = 0.3         # the policy target: (1 - VISIT_MIX) on the move the search played, VISIT_MIX spread as its visits
MAX_ENEMY_HP = 5000     # a fight whose enemies have more HP than this to remove has a placeholder enemy (HP in the millions): its rewards are meaningless


class Batches:
    """The samples as tensors on the device, and the batches of them."""
    def __init__(self, d : dict, rows : np.ndarray, device):
        import torch
        self.torch, self.device, self.rows = torch, device, rows
        self.d = d
        self.scale = torch.tensor(scale_features(d["scale"]), device=device)
        visits = d["visits"].astype(np.float32)
        ptr = d["act_ptr"]
        n_act = np.diff(ptr)
        tot = np.bincount(np.repeat(np.arange(len(n_act)), n_act), visits, minlength=len(n_act))
        share = visits / np.repeat(np.maximum(tot, 1.0), n_act)
        # at 100 simulations the visits are spread almost evenly (88% of uniform entropy) while the move played is the most visited one 96% of the time:
        # the target is mostly the move played, with CHOSEN_MIX of the visit shares
        played = np.zeros_like(share)
        has = d["chosen"] >= 0
        played[(ptr[:-1] + d["chosen"])[has]] = 1.0
        self.pi = np.where(np.repeat(has, n_act), (1 - VISIT_MIX) * played + VISIT_MIX * share, share)
        self.won = d["final"][:, 0].astype(np.float32)
        self.hp = d["final"][:, 1].astype(np.float32) / HP_SCALE
        self.q = d["root"][:, 3].astype(np.float32)

    def batch(self, ids : np.ndarray):
        torch, d, dev = self.torch, self.d, self.device
        sp, ap = d["state_ptr"], d["act_ptr"]
        s_len, a_len = sp[ids + 1] - sp[ids], ap[ids + 1] - ap[ids]
        s_rows = np.repeat(sp[ids] - np.concatenate([[0], np.cumsum(s_len)[:-1]]), s_len) + np.arange(s_len.sum())
        a_rows = np.repeat(ap[ids] - np.concatenate([[0], np.cumsum(a_len)[:-1]]), a_len) + np.arange(a_len.sum())
        t = lambda x, dt=torch.float32: torch.as_tensor(np.ascontiguousarray(x), dtype=dt, device=dev)
        return {"idx": t(d["state_idx"][s_rows], torch.long), "val": t(d["state_val"][s_rows]), "offsets": t(np.concatenate([[0], np.cumsum(s_len)[:-1]]), torch.long),
                "scale": self.scale[t(ids, torch.long)], "actions": t(d["actions"][a_rows], torch.long),
                "act_state": t(np.repeat(np.arange(len(ids)), a_len), torch.long), "pi": t(self.pi[a_rows]),
                "won": t(self.won[ids]), "hp": t(self.hp[ids]), "q": t(self.q[ids]), "n": len(ids)}


class Pairs:
    """The paired fights' first states (pairs.py) as tensors: row 2k is pair k's base deck, 2k + 1 its changed deck."""
    def __init__(self, pairs : list[dict], device):
        import torch
        self.torch, self.device = torch, device
        states = [f for p in pairs for f in (p["base"], p["alt"])]
        self.idx = [np.array(f["idx"], np.int64) for f in states]
        self.val = [np.array(f["val"], np.float32) for f in states]
        self.scale = np.array([f["scale"] for f in states], np.float32)
        self.cost = np.array([f["cost"] for f in states], np.float32)
        self.held = np.array([p["run_seed"] % 10 == 0 for p in pairs])
        self.cards = [p["change"] for p in pairs]

    def batch(self, ids : np.ndarray) -> dict:
        torch, dev = self.torch, self.device
        rows = np.stack([2 * ids, 2 * ids + 1], axis=1).ravel()
        lens = [len(self.idx[r]) for r in rows]
        t = lambda x, dt=torch.float32: torch.as_tensor(np.ascontiguousarray(x), dtype=dt, device=dev)
        return {"idx": t(np.concatenate([self.idx[r] for r in rows]), torch.long), "val": t(np.concatenate([self.val[r] for r in rows])),
                "offsets": t(np.concatenate([[0], np.cumsum(lens)[:-1]]), torch.long), "scale": t(scale_features(self.scale[rows])),
                "hp0": t(self.scale[rows, 0]), "cost": t(self.cost[rows])}


PAIR_BETA = 0.25        # the Huber loss's switch to linear, in HP / HP_SCALE (20 HP): a pair's difference is noisy (about 15 HP of luck)


def pair_losses(model, b) -> tuple[dict, "torch.Tensor"]:
    """The paired fights' losses (in HP / HP_SCALE) and the net's costs (HP) of the batch's states."""
    import torch
    import torch.nn.functional as F
    v = model.values(b["idx"], b["val"], b["offsets"], b["scale"])
    p_win, hp0 = torch.sigmoid(v[:, 0]), b["hp0"]
    hp_lost = hp0 - v[:, 2] * HP_SCALE        # not clipped to [0, HP] as preview does: a clipped end passes no gradient (a net reading 0 HP would never move)
    cost = (1 - p_win) * hp0 + p_win * hp_lost
    c, y = cost.view(-1, 2) / HP_SCALE, b["cost"].view(-1, 2) / HP_SCALE
    return {"pair": F.smooth_l1_loss(c[:, 1] - c[:, 0], y[:, 1] - y[:, 0], beta=PAIR_BETA),
            "pair_abs": F.smooth_l1_loss(c, y, beta=PAIR_BETA)}, cost


def evaluate_pairs(model, pairs : Pairs, ids : np.ndarray) -> dict:
    """The held-out pairs: the losses, the error of the cost difference against guessing none, and their correlation."""
    import torch
    if not len(ids):
        return {}
    model.eval()
    sums, pred = {}, []
    with torch.no_grad():
        for i in range(0, len(ids), 512):
            bi = ids[i:i + 512]
            ls, cost = pair_losses(model, pairs.batch(bi))
            for k, v in ls.items():
                sums[k] = sums.get(k, 0.0) + float(v) * len(bi)
            pred.append(cost.view(-1, 2).cpu().numpy())
    pred = np.concatenate(pred)
    d_net, d_true = pred[:, 1] - pred[:, 0], pairs.cost[2 * ids + 1] - pairs.cost[2 * ids]
    return {**{k: v / len(ids) for k, v in sums.items()}, "delta_mae": float(np.abs(d_net - d_true).mean()),
            "delta_mae0": float(np.abs(d_true).mean()), "delta_corr": float(np.corrcoef(d_net, d_true)[0, 1])}


def losses(model, b):
    import torch
    import torch.nn.functional as F
    value, logits = model(b["idx"], b["val"], b["offsets"], b["scale"], b["actions"], b["act_state"])
    # softmax over each state's moves
    m = torch.full((b["n"],), -1e9, device=logits.device).scatter_reduce(0, b["act_state"], logits, "amax")
    e = torch.exp(logits - m[b["act_state"]])
    z = torch.zeros(b["n"], device=logits.device).index_add(0, b["act_state"], e)
    logp = logits - m[b["act_state"]] - torch.log(z[b["act_state"]])
    policy = -(torch.zeros(b["n"], device=logits.device).index_add(0, b["act_state"], b["pi"] * logp)).mean()
    win = F.binary_cross_entropy_with_logits(value[:, 0], b["won"])
    q = F.smooth_l1_loss(value[:, 1], b["q"])
    mask = b["won"] > 0.5
    hp = F.mse_loss(value[mask, 2], b["hp"][mask]) if mask.any() else value.sum() * 0
    return {"policy": policy, "win": win, "q": q, "hp": hp}, value, logits


def usable(d : dict) -> np.ndarray:
    """The samples trained and measured on: two or more moves (a state with one teaches the policy nothing; the search only runs with two or more),
    no placeholder enemy, a sane mean reward."""
    return np.flatnonzero((np.diff(d["act_ptr"]) > 1) & (d["scale"][:, 2] <= MAX_ENEMY_HP) & (np.abs(d["root"][:, 3]) <= 50))


def evaluate(model, data : Batches, ids : np.ndarray, batch : int) -> dict:
    import torch
    model.eval()
    sums, n, agree, chance, p_all, y_all, q_err = {}, 0, 0, 0.0, [], [], 0.0
    with torch.no_grad():
        for i in range(0, len(ids), batch):
            bi = ids[i:i + batch]
            b = data.batch(bi)
            ls, value, logits = losses(model, b)
            for k, v in ls.items():
                sums[k] = sums.get(k, 0.0) + float(v) * len(bi)
            n += len(bi)
            st, lg, pi = b["act_state"].cpu().numpy(), logits.cpu().numpy(), b["pi"].cpu().numpy()
            starts = np.concatenate([[0], np.flatnonzero(np.diff(st)) + 1])
            for s, e in zip(starts, np.concatenate([starts[1:], [len(st)]])):
                agree += int(np.argmax(lg[s:e]) == np.argmax(pi[s:e]))
                chance += 1.0 / (e - s)
            p_all.append(torch.sigmoid(value[:, 0]).cpu().numpy())
            y_all.append(b["won"].cpu().numpy())
            q_err += float(torch.abs(value[:, 1] - b["q"]).sum())
    if not n:
        return {}
    p, y = np.concatenate(p_all), np.concatenate(y_all)
    return {**{k: v / n for k, v in sums.items()}, "top1": agree / n, "top1_random": chance / n, "auc": auc(p, y), "q_mae": q_err / n,
            "win_rate": float(y.mean()), "win_pred": float(p.mean())}


def auc(p : np.ndarray, y : np.ndarray) -> float:
    pos, neg = p[y > 0.5], p[y <= 0.5]
    if not len(pos) or not len(neg):
        return float("nan")
    order = np.argsort(np.concatenate([pos, neg]))
    ranks = np.empty(len(order))
    ranks[order] = np.arange(1, len(order) + 1)
    return float((ranks[:len(pos)].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


def main():
    import torch
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", nargs="+", required=True, help="folders under data/distill")
    ap.add_argument("--out", required=True)
    ap.add_argument("--epochs", type=int, default=12)
    ap.add_argument("--batch", type=int, default=512)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--hidden", type=int, default=512)
    ap.add_argument("--width", type=int, default=256)
    # dropout biased the q head by about -2.9 when the net is used (eval mode: the value head's ReLU turns dropout's train/eval switch into an offset)
    ap.add_argument("--dropout", type=float, default=0.0)
    ap.add_argument("--weights", default="1,1,0.5,0.5", help="loss weights: policy, win, q, hp")
    ap.add_argument("--pairs", nargs="*", default=[], help="paired fights (data/distill/pairs/NAME.jsonl.gz, pairs.py)")
    ap.add_argument("--pair-weights", default="4,1", help="loss weights: the pairs' cost difference, each cost")
    ap.add_argument("--pair-batch", type=int, default=64, help="pairs per step")
    ap.add_argument("--init", default="", help="start from this model (data/distill/models/NAME) instead of from scratch")
    args = ap.parse_args()
    torch.manual_seed(0)
    dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    parts = [load(DATA / name) for name in args.data]
    d = parts[0] if len(parts) == 1 else _merge(parts)
    n = len(d["chosen"])
    keep = usable(d)
    held = d["run"] % 10 == 0
    train_ids, val_ids = keep[~held[keep]], keep[held[keep]]
    print(f"{n} samples ({len(train_ids)} train, {len(val_ids)} held out) from {len(np.unique(d['run']))} runs on {dev}", flush=True)
    data = Batches(d, keep, dev)
    model = (load_torch(args.init, args.dropout) if args.init else torch_net(args.hidden, args.width, dropout=args.dropout)).to(dev)
    pairs = pair_train = pair_val = None
    if args.pairs:
        from agents.distill.pairs import load_pairs
        pairs = Pairs(load_pairs(args.pairs), dev)
        pair_train, pair_val = np.flatnonzero(~pairs.held), np.flatnonzero(pairs.held)
        print(f"{len(pairs.held)} pairs ({len(pair_train)} train, {len(pair_val)} held out)", flush=True)
        if args.init:
            print(f"{args.init} before training: " + " ".join(f"{k} {v:.4f}" for k, v in evaluate_pairs(model, pairs, pair_val).items()), flush=True)
    pw = dict(zip(("pair", "pair_abs"), map(float, args.pair_weights.split(","))))
    best = None         # (held-out policy + win loss, epoch, weights): every sample of a fight shares its outcome, so the win head memorizes fights after a few epochs
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=args.lr, total_steps=args.epochs * ((len(train_ids) + args.batch - 1) // args.batch))
    w = dict(zip(("policy", "win", "q", "hp"), map(float, args.weights.split(","))))
    rng = np.random.default_rng(0)
    pair_perm, pair_at = None, 0
    for epoch in range(args.epochs):
        model.train()
        t0, tot = time.time(), {}
        perm = rng.permutation(train_ids)
        for i in range(0, len(perm), args.batch):
            ls, _, _ = losses(model, data.batch(perm[i:i + args.batch]))
            loss = sum(w[k] * v for k, v in ls.items())
            if pairs is not None and len(pair_train):
                if pair_perm is None or pair_at + args.pair_batch > len(pair_perm):
                    pair_perm, pair_at = rng.permutation(pair_train), 0
                pls, _ = pair_losses(model, pairs.batch(pair_perm[pair_at:pair_at + args.pair_batch]))
                pair_at += args.pair_batch
                loss = loss + sum(pw[k] * v for k, v in pls.items())
                ls = {**ls, **pls}
            opt.zero_grad()
            loss.backward()
            opt.step()
            sched.step()
            for k, v in ls.items():
                tot[k] = tot.get(k, 0.0) + float(v)
        steps = (len(perm) + args.batch - 1) // args.batch
        ev = evaluate(model, data, val_ids, 2048)
        score = ev.get("policy", 0.0) + ev.get("win", 0.0)
        if pairs is not None:
            ev.update(evaluate_pairs(model, pairs, pair_val))
            score += pw["pair"] * ev.get("pair", 0.0)
        if best is None or score < best[0]:
            best = (score, epoch + 1, {k: v.detach().clone() for k, v in model.state_dict().items()}, ev)
        print(f"epoch {epoch + 1}: train " + " ".join(f"{k} {v / steps:.4f}" for k, v in tot.items()) + "  |  held out " +
              " ".join(f"{k} {v:.4f}" for k, v in ev.items()) + f"  ({time.time() - t0:.0f} s)", flush=True)
    model.load_state_dict(best[2])
    print(f"kept epoch {best[1]}")
    out = export(model, args.out, {"data": args.data, "samples": int(n), "epochs": args.epochs, "best_epoch": best[1], "held_out": best[3],
                                    "pairs": args.pairs, "init": args.init})
    print("saved", out)


def _merge(parts : list) -> dict:
    out = {k: np.concatenate([p[k] for p in parts]) for k in parts[0] if not k.endswith("_ptr")}
    for ptr in ("state_ptr", "act_ptr"):
        chunks, base = [], 0
        for i, p in enumerate(parts):
            chunks.append(p[ptr][(1 if i else 0):] + base)
            base += p[ptr][-1]
        out[ptr] = np.concatenate(chunks)
    return out


if __name__ == "__main__":
    main()
