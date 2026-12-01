"""Paired fights as training data for the distilled net: what one card does to a fight, measured, so the net can learn it.

  python -m agents.distill.pairs --from distill_d0,distill_d1,distill_d2,distill_d3 --out p0 --n 6000 --workers 14

The self-play data labels each state with how its own fight ended: a card's effect (Dark Embrace: -18 HP against Entomancer in one deck) is buried under the
fight's luck, and a deck that has the card is not compared with the same deck without it. Here a self-play fight (the run going into it, the encounter) is
played twice on the same seed with aligned shuffles (experiments.py): with the deck as it was (`base`) and with one card changed (`alt`):
  add      a card of the reward pool, each as likely (rare cards as often as common ones), upgraded with chance UPGRADE_SHARE;
  remove   a card of the deck, each as likely.
Each pair keeps both fights' first states (encode.encode_state, before the first move: what the chooser's preview asks the net about), their scale and how they
ended, in data/distill/pairs/NAME.jsonl.gz; train.py --pairs fits the difference of the net's costs to the measured difference. The searches of the fights
are also recorded as ordinary samples (record.py) in data/distill/NAME/ (train.py --data NAME).
Held out, as for the runs: a pair whose source run's seed is divisible by 10. Running the same command again plays only the pairs not done yet."""
from __future__ import annotations

import argparse
import gzip
import json
import os
import random
import sys
import time
import zlib
from multiprocessing import Pool
from pathlib import Path

from agents.distill import record
from agents.distill.encode import encode_state
from agents.strategy.experiments import REWARD_POOL, apply, read, run_of, source_states

DATA = Path(__file__).resolve().parents[3] / "data" / "distill"
ADD_SHARE = 0.8
UPGRADE_SHARE = 0.3
PILOT = "mcts:100@n4,pw=1,vm=0.3,po"


def design(states : list[dict], n : int, seed : int) -> list[dict]:
    """`n` pairs over `states` (the same seed gives the same list, so a stopped batch resumes where it was)."""
    r = random.Random(seed)
    out = []
    for i in range(n):
        s = r.choice(states)
        deck = s["before"]["deck"]
        if r.random() < ADD_SHARE or not deck:
            change = {"op": "add", "card": r.choice(REWARD_POOL) + ("+" if r.random() < UPGRADE_SHARE else "")}
        else:
            change = {"op": "remove", "card": deck[r.randrange(len(deck))]}
        out.append({"i": i, "source": s["source"], "encounter": s["encounter"], "kind": s["kind"], "before": s["before"], "change": change})
    return out


def fight(before : dict, deck : list[str], encounter : str, kind : str, seed : int, config, label : str, samples : list) -> dict:
    """The fight with this deck: its first state (sparse), scale and result; its searches are appended to `samples`."""
    from sts2_lite.campaign.combat import start_fight
    from sts2_lite.run.streams import GameRng
    from agents.deck_eval.config import DEFAULT
    from agents.selfplay.run import mcts_fight
    from agents.sts2_MCTS import outcome_score
    run = run_of(before, deck)
    game = GameRng(seed)
    sim = start_fight(run, encounter, kind.lower(), game, final_fight=kind == "Boss" and run.act == 3, aligned_shuffle=seed)
    cs = sim.combat_state
    idx, val = encode_state(cs)
    scale = [float(cs.player.current_hp), float(cs.player.max_hp), float(outcome_score.expected_total_hp(cs))]
    own : list = []
    mcts_fight(sim, config, label, DEFAULT.max_turns, lambda: game.scope("combat"), record=own)
    won, hp = outcome_score.is_win(cs), max(0, cs.player.current_hp)
    record.finish(own, won, hp, kind, run.act)
    samples.extend(own)
    return {"idx": idx.tolist(), "val": [round(float(v), 5) for v in val], "scale": scale, "won": bool(won), "hp_after": hp,
            "cost": float(scale[0] - hp) if won else scale[0]}


def job(args) -> dict:
    pair, pilot, out_dir = args
    from agents.selfplay.run import parse_pilot
    config = parse_pilot(pilot).search_config()
    seed = zlib.crc32(f"{pair['source']}/{pair['i']}".encode())
    run_seed = int(pair["source"].split("/")[0])
    samples : list = []
    try:
        base = fight(pair["before"], pair["before"]["deck"], pair["encounter"], pair["kind"], seed, config, f"pair/{pair['i']}", samples)
        alt = fight(pair["before"], apply(pair["before"]["deck"], pair["change"]), pair["encounter"], pair["kind"], seed, config, f"pair/{pair['i']}", samples)
    except Exception as error:
        return dict(pair, error=f"{type(error).__name__}: {error}"[:300])
    # the file's number keeps the source run's last digit, so load()'s run % 10 holds out the same pairs
    record.save(samples, Path(out_dir) / f"{pair['i'] * 10 + run_seed % 10}.npz")
    return dict(pair, seed=seed, run_seed=run_seed, pilot=pilot, base=base, alt=alt)


def load_pairs(names : list[str]) -> list[dict]:
    out = []
    for name in names:
        out += [p for p in read(DATA / "pairs" / f"{name}.jsonl.gz") if not p.get("error")]
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--from", dest="sources", required=True, help="comma separated self-play folders (data/selfplay) whose fights to start from")
    p.add_argument("--out", required=True)
    p.add_argument("--n", type=int, default=6000)
    p.add_argument("--pilot", default=PILOT)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--kinds", default="Elite,Boss")
    p.add_argument("--workers", type=int, default=os.cpu_count() or 1)
    args = p.parse_args(argv)
    path = DATA / "pairs" / f"{args.out}.jsonl.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    meta_file = path.with_name(f"{args.out}.meta.json")
    meta = {"from": args.sources, "pilot": args.pilot, "seed": args.seed, "kinds": args.kinds}
    if meta_file.exists() and json.loads(meta_file.read_text()) != meta:
        print(f"{meta_file} has other settings ({meta_file.read_text().strip()}): use another --out, or the same settings", file=sys.stderr)
        return 1
    meta_file.write_text(json.dumps(meta))
    states = source_states(args.sources.split(","), tuple(args.kinds.split(",")))
    done = {e["i"] for e in read(path) if not e.get("error")}
    todo = [e for e in design(states, args.n, args.seed) if e["i"] not in done]
    print(f"{path}: {len(states)} fights to start from, {len(done)} pairs done, {len(todo)} to play at {args.pilot}, {args.workers} workers", flush=True)
    start, last, failed = time.perf_counter(), time.perf_counter(), 0
    with Pool(args.workers) as pool:
        for k, res in enumerate(pool.imap_unordered(job, [(e, args.pilot, str(DATA / args.out)) for e in todo], chunksize=1), 1):
            with gzip.open(path, "at", encoding="utf-8") as f:
                f.write(json.dumps(res, separators=(",", ":")) + "\n")
            failed += bool(res.get("error"))
            if time.perf_counter() - last > 60 or k == len(todo):
                last = time.perf_counter()
                rate = k / (last - start)
                print(f"{len(done) + k}/{len(done) + len(todo)} pairs ({failed} failed)  {rate * 3600:.0f}/h  ~{(len(todo) - k) / rate / 3600:.1f} h left", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
