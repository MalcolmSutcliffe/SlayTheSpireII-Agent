"""How good the net's moves are, counting a move as right when it is as good as the search's (order-equivalent plays are common):

  python -m agents.distill.accuracy --model n3 --data d0 d1

On the held-out searches (seed divisible by 10), the net's top move against the move the search played:
  exact      the same move (as train.py's top1, but against the move played)
  same       the same move up to identical cards: two copies of Strike in hand are two moves that encode the same, and the net cannot tell them apart
  equiv@e    the search rated the net's move within e of the move it played (the root's mean reward per move, `q`)
  regret     the mean of max(0, q(played) - q(net's move)): what the net's choice costs by the search's own estimate (a win is worth 20 + HP / start HP)
  unvisited  the net's move got no visits (no q: counted as not equivalent, left out of regret)
  blunder    the net's move was rated more than BLUNDER below the played one (about a sure win given away) and had at least SURE_VISITS rollouts
             (with 2 or 3 rollouts one lost one puts q near 0: the move may be fine)
Left out: searches where some move's q is beyond Q_LIMIT (a placeholder enemy with HP in the millions makes the rewards meaningless).
Each with what a uniformly random move gets, and the mean number of moves the search rated as good as the one it played.
q at 100 simulations is noisy (each move has about 100 / moves rollouts), so equiv and regret are estimates."""
from __future__ import annotations

import argparse
import json

import numpy as np

from agents.distill.net import MODELS, torch_net
from agents.distill.record import load
from agents.distill.train import DATA, Batches, _merge, usable

EPS = (0.02, 0.05, 0.1)
BLUNDER, SURE_VISITS, Q_LIMIT = 5.0, 10, 50.0


def load_torch(name : str, dev):
    import torch
    meta = json.loads((MODELS / name / "meta.json").read_text())
    cfg = meta["cfg"]
    model = torch_net(cfg["hidden"], cfg["width"], cfg["act_dim"]).to(dev)
    with np.load(MODELS / name / "model.npz") as z:
        model.load_state_dict({k: torch.tensor(z[k]) for k in z.files})
    return model.eval()


def measure(model, data : Batches, d : dict, ids : np.ndarray, batch : int = 2048) -> dict:
    import torch
    ap, acts, q, chosen = d["act_ptr"], d["actions"], d["q"], d["chosen"]
    net, rnd = {}, {}
    add = lambda m, k, v: m.__setitem__(k, m.get(k, 0.0) + v)
    n_states, n_regret, n_regret_r, n_equiv_moves = 0, 0, 0, 0.0
    for i in range(0, len(ids), batch):
        bi = ids[i:i + batch]
        b = data.batch(bi)
        with torch.no_grad():
            _, lg = model(b["idx"], b["val"], b["offsets"], b["scale"], b["actions"], b["act_state"])
        lg, off = lg.cpu().numpy(), 0
        for s in bi:
            a, e = ap[s], ap[s + 1]
            l, mv, qs, c = lg[off:off + e - a], acts[a:e], q[a:e], chosen[s]
            off += e - a
            if c < 0 or np.isnan(qs[c]) or np.nanmax(np.abs(qs)) > Q_LIMIT:
                continue
            vis = d["visits"][a:e]
            n_states += 1
            k = int(np.argmax(l))
            same = np.all(mv == mv[c], axis=1)
            ok_q = ~np.isnan(qs)
            gap = np.where(ok_q, qs[c] - qs, np.inf)
            add(net, "exact", float(k == c)); add(rnd, "exact", 1.0 / len(l))
            add(net, "same", float(same[k])); add(rnd, "same", same.mean())
            for eps in EPS:
                add(net, f"equiv@{eps}", float(gap[k] <= eps)); add(rnd, f"equiv@{eps}", float((gap <= eps).mean()))
            n_equiv_moves += float((gap <= 0.05).sum())
            sure = (gap > BLUNDER) & (vis >= SURE_VISITS)
            add(net, "blunder", float(sure[k])); add(rnd, "blunder", float(sure.mean()))
            add(net, "unvisited", float(not ok_q[k])); add(rnd, "unvisited", float((~ok_q).mean()))
            if ok_q[k]:
                add(net, "regret", max(0.0, float(gap[k]))); n_regret += 1
            add(rnd, "regret", float(np.maximum(0.0, gap[ok_q]).mean())); n_regret_r += 1
    out = {}
    for name, m in (("net", net), ("random", rnd)):
        out[name] = {k: v / (n_regret if (k == "regret" and name == "net") else n_regret_r if k == "regret" else n_states) for k, v in m.items()}
    out["states"] = n_states
    out["moves_as_good_as_played@0.05"] = n_equiv_moves / max(1, n_states)
    return out


def main():
    import torch
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", nargs="+", required=True)
    ap.add_argument("--data", nargs="+", required=True)
    args = ap.parse_args()
    dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    parts = [load(DATA / name) for name in args.data]
    d = parts[0] if len(parts) == 1 else _merge(parts)
    keep = usable(d)
    ids = keep[d["run"][keep] % 10 == 0]
    data = Batches(d, keep, dev)
    for name in args.model:
        r = measure(load_torch(name, dev), data, d, ids)
        print(f"{name}: {r['states']} held-out searches, {r['moves_as_good_as_played@0.05']:.2f} moves per search as good as the one played (within 0.05)")
        for k in r["net"]:
            print(f"  {k:<11} net {r['net'][k]:.3f}   random {r['random'][k]:.3f}")


if __name__ == "__main__":
    main()
