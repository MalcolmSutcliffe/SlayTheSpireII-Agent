"""The distilled net as a fight forecaster out of combat: a run's snapshot and an encounter -> P(lose), HP lost if won, expected cost.

  preview(net, before, encounter, kind[, deck])   (before: a self-play snapshot, choosers.snapshot; deck: card keys, default the snapshot's)

Round 1 of the fight is set up from the snapshot (experiments.run_of, combat.start_fight: shuffled, opening hand drawn, start-of-combat relics applied)
SHUFFLES times, with aligned shuffles (decks that differ by a card draw their common cards in the same order), and the net's value heads are averaged.
cost = P(lose) * HP going in + (1 - P(lose)) * HP lost if won, as strength_model's.

  python -m agents.distill.preview --model n3 --runs distill_d0 distill_d1

checks the forecasts on the held-out runs' fights (seed divisible by 10, which the net did not train on) against the fight tables (path_eval: act, kind
and HP only) and the strength model (s1: the deck as a sum of card values), per fight kind: log loss and AUC of P(lose), the error of HP lost in won
fights, and of the cost (what the fight really took: HP lost, all of it when lost)."""
from __future__ import annotations

import argparse
import gzip
import json
import math

import numpy as np

from agents.distill.encode import encode_state
from agents.distill.net import NumpyNet
from agents.sts2_MCTS import outcome_score

SHUFFLES = 8


def fight_start(before : dict, deck : list[str], encounter : str, kind : str, seed : int):
    from sts2_lite.campaign.combat import start_fight
    from sts2_lite.run.streams import GameRng
    from agents.strategy.experiments import run_of
    run = run_of(before, deck)
    return start_fight(run, encounter, kind.lower(), GameRng(seed), final_fight=kind == "Boss" and run.act == 3, aligned_shuffle=seed).combat_state


def preview(net : NumpyNet, before : dict, encounter : str, kind : str, deck : list[str] | None = None, shuffles : int = SHUFFLES, seed : int = 0) -> dict:
    deck = before["deck"] if deck is None else deck
    p_win, hp_won = [], []
    for k in range(shuffles):
        cs = fight_start(before, deck, encounter, kind, seed + k)
        h = net.embed(*encode_state(cs))
        p, _, hp = net.value(h, np.array([cs.player.current_hp, cs.player.max_hp, outcome_score.expected_total_hp(cs)], np.float32))
        p_win.append(p)
        hp_won.append(hp)
    hp0 = before["hp"]
    p_lose = 1.0 - float(np.mean(p_win))
    hp_lost = float(np.clip(hp0 - np.mean(hp_won), 0, hp0))
    return {"p_lose": p_lose, "hp_lost": hp_lost, "cost": p_lose * hp0 + (1 - p_lose) * hp_lost}


def _runs(name : str) -> list[dict]:
    from agents.selfplay.suite import OUT_ROOT
    return [json.loads(line) for line in gzip.open(OUT_ROOT / name / "runs.jsonl.gz")]


def _report(name : str, rows : list[dict], key : str):
    for kind in ("Monster", "Elite", "Boss", "all"):
        rs = [r for r in rows if kind == "all" or r["kind"] == kind]
        if not rs:
            continue
        y = np.array([0.0 if r["won"] else 1.0 for r in rs])
        p = np.clip(np.array([r[key]["p_lose"] for r in rs]), 1e-4, 1 - 1e-4)
        won = y < 0.5
        hl_true = np.array([r["hp0"] - r["hp_after"] for r in rs])
        hl = np.array([r[key]["hp_lost"] for r in rs])
        cost_true = np.where(won, hl_true, [r["hp0"] for r in rs])
        cost = np.array([r[key]["cost"] for r in rs])
        ll = float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))
        print(f"  {name:<9} {kind:<8} n {len(rs):>5}  lost {y.mean():.3f}  pred {p.mean():.3f}  logloss {ll:.4f}  auc {_auc(p, y):.3f}  "
              f"hp-lost mae {np.abs(hl - hl_true)[won].mean():5.2f}  cost mae {np.abs(cost - cost_true).mean():5.2f}")


def _auc(p, y):
    from agents.distill.train import auc
    return auc(p, y)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="n3")
    ap.add_argument("--runs", nargs="+", required=True, help="self-play folders under data/selfplay")
    ap.add_argument("--shuffles", type=int, default=SHUFFLES)
    ap.add_argument("--limit", type=int, default=0, help="at most this many fights (0: all)")
    args = ap.parse_args()
    from agents.strategy.card_chooser import load_strength
    from agents.strategy.fight_model import fight_rows
    from agents.strategy.path_eval import fight_kind, load_tables
    net, tables, strength = NumpyNet.load(args.model), load_tables(), load_strength("s1")
    for name in args.runs:
        fights = [f for f in fight_rows([r for r in _runs(name) if r["seed"] % 10 == 0]) if f["kind"] in ("Monster", "Elite", "Boss")]
        if args.limit:
            fights = fights[:args.limit]
        s = strength.predict(fights)
        rows, failed = [], 0
        for i, f in enumerate(fights):
            b = f["before"]
            try:
                n = preview(net, b, f["encounter"], f["kind"], shuffles=args.shuffles, seed=f["seed"] * 100 + i)
            except Exception:
                failed += 1
                continue
            kind = fight_kind(f)
            t = tables.boss(b["act"], f["encounter"]) if kind == "boss" else tables.get(b["act"], kind)
            p, hl = t.at(b["hp"])
            hl = min(hl, b["hp"])
            rows.append({"kind": f["kind"], "won": f["won"], "hp0": b["hp"], "hp_after": f["hp_after"], "net": n,
                         "tables": {"p_lose": p, "hp_lost": hl, "cost": p * b["hp"] + (1 - p) * hl},
                         "strength": {k: float(s[k][i]) for k in ("p_lose", "hp_lost", "cost")}})
        print(f"{name}: {len(rows)} held-out fights ({failed} could not be set up)")
        for key in ("tables", "strength", "net"):
            _report(key, rows, key)


if __name__ == "__main__":
    main()
