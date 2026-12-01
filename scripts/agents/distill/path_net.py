"""The distilled net's say in the smart path (path_eval.SmartPlanner): the fight tables shifted by how this deck compares with a typical one at this point.

The tables (path_eval.FightTables) give P(lose) = sigmoid(a + b * HP) and the HP lost when won per act and fight kind, from the decks runs had when they
fought (so they include the deck growing on the way), not the deck at hand. The net forecasts a fight for the deck at hand (preview.preview), but it is the
deck of now against a fight later on: early in an act it rates the boss harder than the tables, late in it easier (the deck grows in between). So:

  raw(kind)      = logit(net P(lose), mean over the act's pool of that kind) - logit(table P(lose)) at the HP now;  and net HP lost - table HP lost
  centered(kind) = raw - mean raw of the logged runs at the same (act, kind, fights fought this act)   (what is left: this deck against a typical one)
  a' = a + lam * centered logit,  c' = c + lam_hp * centered HP lost

lam is fitted (fit below) on the logged runs: the act's boss result against the table's forecast at the boss's entry HP plus lam * the centered boss
shift seen earlier in the act; lam_hp the same way on the HP the boss fight took.

  python -m agents.distill.path_net --model n3 --runs distill_d0 distill_d1     -> data/distill/models/n3/path.json (the means and lam)"""
from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass

import numpy as np

from agents.distill.net import MODELS, NumpyNet
from agents.distill.preview import _runs, preview

KINDS = ("weak", "regular", "elite", "boss")
ROOM = {"weak": "Monster", "regular": "Monster", "elite": "Elite", "boss": "Boss"}
P_CLIP = 0.002          # below it, logits are noise (P(lose) 1e-4 vs 1e-3 changes no route)
SHUFFLES = 2            # per encounter of a pool (4 for the boss: one encounter)


def _logit(p : float) -> float:
    p = min(max(p, P_CLIP), 1 - P_CLIP)
    return math.log(p / (1 - p))


def act_of_boss(boss : str | None):
    from sts2_lite.encounters.acts import ACTS
    return next((a for a in ACTS.values() if any(e.id == boss for e in a.bosses)), None)


def fights_bucket(fights : int) -> int:
    return min(fights // 2, 3)


def pools(act_obj, boss : str) -> dict[str, list[str]]:
    return {"weak": [e.id for e in act_obj.weak], "regular": [e.id for e in act_obj.regular], "elite": [e.id for e in act_obj.elites], "boss": [boss]}


def raw_offsets(net : NumpyNet, tables, snap : dict, act : int, act_obj, boss : str, seed : int = 0) -> dict[str, tuple[float, float]]:
    """kind -> (net logit P(lose) - table's, net HP lost - table's), at the snapshot's HP."""
    hp, out = int(snap["hp"]), {}
    for kind, encs in pools(act_obj, boss).items():
        if not encs:
            continue
        n = [preview(net, snap, e, ROOM[kind], shuffles=4 if kind == "boss" else SHUFFLES, seed=seed + i) for i, e in enumerate(encs)]
        p_net, hl_net = float(np.mean([x["p_lose"] for x in n])), float(np.mean([x["hp_lost"] for x in n]))
        t = tables.boss(act, boss) if kind == "boss" else tables.get(act, kind)
        p_t, hl_t = t.at(hp)
        out[kind] = (_logit(p_net) - _logit(p_t), hl_net - min(hl_t, hp))
    return out


@dataclass
class PathNet:
    """The fitted means and shrinks; adjust() is SmartPlanner's hook."""
    net : NumpyNet
    means : dict            # "act,kind,bucket" -> [mean logit shift, mean HP-lost shift]
    lam : float
    lam_hp : float

    @classmethod
    def load(cls, model : str) -> "PathNet":
        d = json.loads((MODELS / model / "path.json").read_text())
        return cls(NumpyNet.load(model), d["means"], d["lam"], d["lam_hp"])

    def adjust(self, fights_of : dict, tables, snap : dict, act : int, boss : str | None, fights : int) -> dict:
        from agents.strategy.path_eval import Fight
        act_obj = act_of_boss(boss)
        if act_obj is None or snap.get("hp", 0) <= 0:
            return fights_of
        raw = raw_offsets(self.net, tables, snap, act, act_obj, boss)
        out = dict(fights_of)
        for kind, (dl, dh) in raw.items():
            m = self.means.get(f"{min(act, 3)},{kind},{fights_bucket(fights)}")
            if m is None or kind not in out:
                continue
            f = out[kind]
            out[kind] = Fight(f.a + self.lam * (dl - m[0]), f.b, f.c + self.lam_hp * (dh - m[1]), f.d, f.sd, f.n)
        return out


def _snapshots(runs : list[dict]):
    """(run, room index, snapshot, act, fights fought this act before it) for each room of each run whose act's boss is known."""
    for r in runs:
        rooms, count = r["rooms"], {}
        for j, s in enumerate(rooms):
            act = s["act"]
            if s.get("boss") and s["hp"] > 0 and act <= 3:
                yield r, j, s, act, count.get(act, 0)
            if s.get("room") in ("Monster", "Elite", "Boss"):
                count[act] = count.get(act, 0) + 1


def _boss_result(r : dict, act : int):
    """The act's boss fight of the run: (entry HP, lost, HP lost), or None when the run did not reach it."""
    f = next((f for f in r.get("fight_log") or [] if f["kind"] == "Boss" and f["before"]["act"] == act and not f.get("error")), None)
    if f is None:
        return None
    hp0 = f["before"]["hp"]
    return hp0, (not f["won"]), (hp0 - f["hp_after"]) if f["won"] else None


def main():
    from agents.strategy.path_eval import load_tables
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="n3")
    ap.add_argument("--runs", nargs="+", required=True)
    ap.add_argument("--max-runs", type=int, default=600, help="per folder")
    args = ap.parse_args()
    net, tables = NumpyNet.load(args.model), load_tables()
    rows = []
    for name in args.runs:
        runs = [r for r in _runs(name) if r["seed"] % 10 != 0][:args.max_runs]        # the net's held-out runs stay out of this too
        for r, j, s, act, fights in _snapshots(runs):
            act_obj = act_of_boss(s["boss"])
            if act_obj is None:
                continue
            try:
                raw = raw_offsets(net, tables, s, act, act_obj, s["boss"], seed=r["seed"] * 100 + j)
            except Exception:
                continue
            rows.append({"act": act, "bucket": fights_bucket(fights), "raw": raw, "boss": _boss_result(r, act), "boss_id": s["boss"]})
        print(f"{name}: {len(rows)} snapshots so far", flush=True)
    means = {}
    for act in (1, 2, 3):
        for kind in KINDS:
            for b in range(4):
                v = [x["raw"][kind] for x in rows if x["act"] == act and x["bucket"] == b and kind in x["raw"]]
                if len(v) >= 30:
                    means[f"{act},{kind},{b}"] = [float(np.mean([a for a, _ in v])), float(np.mean([h for _, h in v]))]
    # lam: the boss result against the table's forecast at the boss's entry HP, plus lam * the centered shift seen at this snapshot
    xs, zs, ys, hx, hy = [], [], [], [], []
    for x in rows:
        m = means.get(f"{x['act']},boss,{x['bucket']}")
        if m is None or x["boss"] is None:
            continue
        hp0, lost, hl = x["boss"]
        t = tables.boss(x["act"], x["boss_id"])
        p, hl_t = t.at(hp0)
        xs.append(x["raw"]["boss"][0] - m[0]); zs.append(_logit(p)); ys.append(float(lost))
        if hl is not None:
            hx.append(x["raw"]["boss"][1] - m[1]); hy.append(hl - min(hl_t, hp0))
    xs, zs, ys = map(np.array, (xs, zs, ys))
    lam = 0.0
    for _ in range(200):            # Newton on one coefficient: P(lost) = sigmoid(table logit + lam * centered shift)
        p = 1 / (1 + np.exp(-(zs + lam * xs)))
        g, h = float(np.sum((ys - p) * xs)), float(np.sum(p * (1 - p) * xs * xs)) + 1e-9
        lam += g / h
        if abs(g / h) < 1e-6:
            break
    se = 1 / math.sqrt(float(np.sum(p * (1 - p) * xs * xs)))
    ll0 = float(-np.mean(ys * np.log(1 / (1 + np.exp(-zs))) + (1 - ys) * np.log(1 - 1 / (1 + np.exp(-zs)))))
    ll1 = float(-np.mean(ys * np.log(p) + (1 - ys) * np.log(1 - p)))
    hx, hy = np.array(hx), np.array(hy)
    lam_hp = float(np.dot(hx, hy) / max(1e-9, np.dot(hx, hx)))
    print(f"{len(rows)} snapshots; boss fit on {len(xs)}: lam {lam:.3f} ± {se:.3f} (logloss {ll0:.4f} -> {ll1:.4f}); lam_hp {lam_hp:.3f} on {len(hx)} won boss fights")
    for k in sorted(means):
        print(f"  {k}: {means[k][0]:+.2f} logit, {means[k][1]:+.1f} HP")
    out = MODELS / args.model / "path.json"
    out.write_text(json.dumps({"runs": args.runs, "means": means, "lam": max(0.0, lam), "lam_hp": max(0.0, lam_hp), "boss_fit": {"n": len(xs), "se": se, "ll_table": ll0, "ll_net": ll1}}, indent=1))
    print("saved", out)


if __name__ == "__main__":
    main()
