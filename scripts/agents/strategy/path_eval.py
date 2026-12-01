"""A path evaluator: expectimax over the act map, with each fight's risk from self-play fight logs.

  SmartPlanner(FightTables.load()).choose(decision, snap)  -> the map option to take
  python -m agents.strategy.path_eval --runs h2h_strength_score_ev2 [...]   fits the tables (data/selfplay/models/path/fights.json)

The value of a state (map node, HP, fights fought this act, a shop seen) is V = E[survive the act * (1 + R)], R being the rewards picked up on the way (relics,
card rewards, upgrades, events, the first shop), in "acts survived" (PathWeights). After each fight the route is chosen again on the HP that is left, so a
path that keeps a safer branch open is worth more than one that commits early.

A fight is P(lose) = sigmoid(a + b * HP at entry) and the HP lost when won (mean c + d * HP, spread sd), fitted per act and fight kind (weak, regular, elite,
boss) on self-play fights (FightTables.fit): the decks they were played with are the decks a run has by then, so the tables include the deck growing on the
way. The current deck is not used, unless `adjust` is given ("+net": distill/path_net.py shifts the tables by the net's forecast for this deck). A won fight's HP loss is one of three equally likely outcomes (mean - k sd, mean, mean + k sd; k = sqrt(1.5)),
so a bad draw in an elite can send the route to a rest site. Monsters are the act's weak pool
for its first `weak_rooms` fights, then its regular pool; elites are the act's elite pool; the boss is the act's boss. The boss ends the act: V = P(win).
A "?" room is a monster, a shop, a treasure room or an event with the base odds (UNKNOWN_ODDS). A rest site heals 30% of max HP or upgrades a card, whichever
is worth more; rest(hp) makes that choice at the rest site itself. Gold is not tracked: the first shop on a route is worth its gold estimate (gold now plus GOLD_PER_FLOOR per floor before it)."""
from __future__ import annotations

import argparse
import functools
import gzip
import json
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from agents.decision import Decision, Option
from agents.route import node_kind
from sts2_lite.encounters.acts import ACTS
from sts2_lite.relic.run_hooks import REST_HEAL_SHARE

SPREAD = (-math.sqrt(1.5), 0.0, math.sqrt(1.5))      # three equally likely outcomes with the normal's mean and variance
UNKNOWN_ODDS = {"combat": 0.15, "shop": 0.04, "treasure": 0.03, "event": 0.78}
GOLD_PER_FLOOR = 20.0
TIE = 1e-9                  # rest(): heal and smith worth the same (to rounding) is a tie


@dataclass(frozen=True)
class PathWeights:
    """Rewards, in acts survived (the act-1 value; act 2 and act 3 scale them by `act_scale`: fewer fights are left to use them)."""
    relic : float = 0.08
    early_card : float = 0.03       # a card reward from the act's first EARLY_CARDS fights
    card : float = 0.012
    upgrade : float = 0.05
    event : float = 0.01
    shop_per_100_gold : float = 0.03
    act_scale : tuple = (1.0, 0.9, 0.55)
    boss_hp_cap : float = 1.0       # boss-entry HP above this share of max HP is worth nothing (1.0: all of it counts); a test of spending it on upgrades and elites
# Relic and upgrade values from self-play boss fights (2026-11-21). With the boss fixed, a relic lowers the log-odds of losing by about 0.11 (act 2) and
# 0.08 (act 3), an upgrade by about 0.06. A reward's value is the sum, over the bosses left, of that change times P(lose); that gives these values and scales.

EARLY_CARDS = 3
PATH_WEIGHTS = PathWeights()


class Fight:
    """One fight kind of one act: P(lose) = sigmoid(a + b * hp / 80); HP lost when won = max(0, c + d * hp / 80), spread sd."""
    def __init__(self, a, b, c, d, sd, n=0):
        self.a, self.b, self.c, self.d, self.sd, self.n = a, b, c, d, sd, n

    def at(self, hp : int) -> tuple[float, float]:
        if hp <= 0:
            return 1.0, 0.0
        x = hp / 80.0
        return float(1 / (1 + np.exp(-(self.a + self.b * x)))), max(0.0, self.c + self.d * x)

    def to_json(self):
        return {k: round(float(getattr(self, k)), 5) for k in ("a", "b", "c", "d", "sd")} | {"n": self.n}


def fight_kind(f : dict) -> str:
    return {"Elite": "elite", "Boss": "boss"}.get(f["kind"]) or ("weak" if str(f.get("encounter", "")).endswith("_WEAK") else "regular")


BOSS_MIN_FIGHTS = 30


def _logistic(X, y, l2):
    """Newton steps on the ridge logistic loss."""
    w = np.zeros(X.shape[1])
    for _ in range(50):
        p = 1 / (1 + np.exp(-X @ w))
        g = X.T @ (p - y) + l2 * len(y) * w
        H = (X * (p * (1 - p))[:, None]).T @ X + l2 * len(y) * np.eye(len(w))
        w -= np.linalg.solve(H, g)
    return w


class FightTables:
    """Fight per (act, kind); per boss as (act, "boss:" + encounter), sharing the act's boss slope and HP loss."""
    def __init__(self, table : dict):
        self.table = table

    def get(self, act : int, kind : str) -> Fight:
        return self.table.get((min(max(act, 1), 3), kind)) or self.table[(1, kind)]

    def boss(self, act : int, encounter : str | None) -> Fight:
        return self.table.get((min(max(act, 1), 3), f"boss:{encounter}")) or self.get(act, "boss")

    @classmethod
    def fit(cls, fights : list[dict], l2 : float = 1e-3) -> "FightTables":
        table = {}
        for key in sorted({(f["before"]["act"], fight_kind(f)) for f in fights}):
            fs = [f for f in fights if (f["before"]["act"], fight_kind(f)) == key]
            x = np.array([f["before"]["hp"] / 80.0 for f in fs]); y = np.array([0.0 if f["won"] else 1.0 for f in fs])
            X = np.stack([np.ones_like(x), x], 1)
            w = _logistic(X, y, l2)
            won = y < 0.5
            hl = np.array([f["before"]["hp"] - f["hp_after"] for f in fs])[won]
            c, d = np.linalg.lstsq(X[won], hl, rcond=None)[0] if won.sum() > 2 else (float(hl.mean() if len(hl) else 0), 0.0)
            sd = float(np.std(hl - (c + d * x[won]))) if won.sum() > 2 else 0.0
            table[key] = Fight(float(w[0]), float(w[1]), float(c), float(d), sd, len(fs))
            encs = [e for e in sorted({f["encounter"] for f in fs}) if sum(f["encounter"] == e for f in fs) >= BOSS_MIN_FIGHTS]
            if key[1] == "boss" and encs:     # one intercept per boss, one slope (the rest of the bosses share an intercept)
                Xb = np.stack([np.array([f["encounter"] == e for f in fs], float) for e in encs] + [np.array([f["encounter"] not in encs for f in fs], float), x], 1)
                wb = _logistic(Xb, y, l2)
                for i, e in enumerate(encs):
                    table[(key[0], f"boss:{e}")] = Fight(float(wb[i]), float(wb[-1]), float(c), float(d), sd, int(Xb[:, i].sum()))
        return cls(table)

    def save(self, path : Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({f"{a}|{k}": f.to_json() for (a, k), f in self.table.items()}, indent=1))

    @classmethod
    def load(cls, path : Path | None = None) -> "FightTables":
        path = path or default_path()
        data = json.loads(path.read_text())
        return cls({(int(k.split("|", 1)[0]), k.split("|", 1)[1]): Fight(**v) for k, v in data.items()})


@functools.lru_cache(maxsize=2)
def load_tables(path : str | None = None) -> FightTables:
    return FightTables.load(Path(path) if path else None)


def default_path() -> Path:
    from agents.selfplay.suite import OUT_ROOT
    return OUT_ROOT / "models" / "path" / "fights.json"


class SmartPlanner:
    def __init__(self, tables : FightTables, weights : PathWeights = PATH_WEIGHTS, adjust=None):
        """`adjust(fights_of, tables, snap, act, boss, fights) -> fights_of`: changes the act's fights for the deck at hand (distill/path_net.PathNet.adjust)."""
        self.tables, self.w, self.adjust = tables, weights, adjust
        self.last : dict = {}           # the last choice's value per option (for logs and tests)
        self.at = None                  # (search, the node chosen, fights, shop seen) of the last choice: a rest site there is rated by rest()

    # --------------------------------------------------------------- choose
    def choose(self, decision : Decision, snap : dict | None = None) -> Option:
        state, player = decision.state, decision.player
        snap = snap or self.snapshot(state, player)
        ctx = state.get("context") or {}
        act = int(ctx.get("act", snap.get("act", 1)) or 1)
        scale = self.w.act_scale[min(max(act, 1), 3) - 1]
        act_id, boss = state.get("act_model"), (state.get("boss") or {}).get("encounter")
        nodes = {(n["col"], n["row"]): n for n in state.get("nodes") or ()}
        visited = state.get("visited") or []
        fights = sum(node_kind(v.get("type")) == "combat" for v in visited)
        shop_seen = any(node_kind(v.get("type")) == "shop" for v in visited)
        here = (state.get("current_position") or {}).get("row")
        if here is None:
            here = min((o.data or {}).get("row", 0) for o in decision.options) - 1
        act_obj = ACTS.get(act_id) if act_id else None
        fights_of = {k: self.tables.get(act, k) for k in ("weak", "regular", "elite")} | {"boss": self.tables.boss(act, boss or snap.get("boss"))}
        if self.adjust is not None:
            fights_of = self.adjust(fights_of, self.tables, snap, act, boss or snap.get("boss"), fights)
        search = _Search(fights_of, nodes, self.w, scale, int(snap["max_hp"]), float(snap.get("gold", 0)), here,
                         act_obj.weak_rooms if act_obj else EARLY_CARDS)
        best, self.last = None, {}
        for opt in decision.options:
            d = opt.data or {}
            coord = (d.get("col"), d.get("row"))
            if coord not in nodes:
                nodes[coord] = {"col": coord[0], "row": coord[1], "type": d.get("type"), "children": []}
            v, _ = search.value(coord, int(snap["hp"]), fights, shop_seen)
            self.last[coord] = v
            key = (v, -(coord[0] or 0))
            if best is None or key > best[0]:
                best = (key, opt)
        d = best[1].data or {}
        self.at = (search, (d.get("col"), d.get("row")), fights, shop_seen)
        return best[1]

    def rest(self, hp : int) -> str | None:
        """At the rest site the last choice went to: "HEAL" or "SMITH", whichever the rest of the act is worth more after (None: no map choice to go by)."""
        if self.at is None:
            return None
        search, coord, fights, shop_seen = self.at
        if node_kind((search.nodes.get(coord) or {}).get("type")) != "rest":
            return None
        heal = search.next(coord, min(search.max_hp, hp + search.heal), fights, shop_seen)
        smith = search.bonus(coord, hp, fights, shop_seen, self.w.upgrade)
        self.rest_values = (heal[0], smith[0])        # what each is worth (acts survived), for a log
        return "HEAL" if heal[0] > smith[0] + TIE else "SMITH"      # a tie (no fight before the next rest site: heal there instead) upgrades now

    @staticmethod
    def snapshot(state : dict, player : dict) -> dict:
        ctx = state.get("context") or {}
        from agents.selfplay.choosers import card_key
        return {"act": ctx.get("act", 1), "floor": ctx.get("floor", 0), "ascension": ctx.get("ascension", 0), "boss": (state.get("boss") or {}).get("encounter"),
                "hp": player.get("hp", player.get("current_hp", 1)), "max_hp": player.get("max_hp", 80), "gold": player.get("gold", 0),
                "deck": [card_key(c) for c in player.get("deck") or []], "relics": [str(r.get("id")) for r in player.get("relics") or []],
                "potions": [str(p.get("id")) for p in player.get("potions") or [] if p]}


class _Search:
    """The memoized expectimax of one map decision. value(...) -> (V, S): V = E[survive * (1 + R)], S = P(survive the rest of the act)."""
    def __init__(self, tables, nodes, w : PathWeights, scale : float, max_hp : int, gold : float, here : int, weak_rooms : int):
        self.t, self.nodes, self.w, self.scale, self.max_hp, self.gold, self.here, self.weak_rooms = tables, nodes, w, scale, max_hp, gold, here, weak_rooms
        self.heal = int(max_hp * REST_HEAL_SHARE)
        self.memo : dict = {}

    def value(self, coord, hp : int, fights : int, shop_seen : bool) -> tuple[float, float]:
        key = (coord, hp, min(fights, 8), shop_seen)
        if key not in self.memo:
            self.memo[key] = self._value(coord, hp, fights, shop_seen)
        return self.memo[key]

    def next(self, coord, hp : int, fights : int, shop_seen : bool) -> tuple[float, float]:
        """The best child (the route is chosen again here, on this HP)."""
        children = (self.nodes.get(coord) or {}).get("children") or []
        if not children:
            return 1.0, 1.0
        return max((self.value(tuple(c), hp, fights, shop_seen) for c in children), key=lambda vs: vs[0])

    def fight(self, table : Fight, coord, hp, fights, shop_seen, reward : float) -> tuple[float, float]:
        p, hl = table.at(hp)
        v = s = 0.0
        for k in SPREAD:
            hp2 = max(1, min(hp, int(round(hp - max(0.0, hl + k * table.sd)))))
            cv, cs = self.next(coord, hp2, fights + 1, shop_seen)
            v += (cv + reward * self.scale * cs) / len(SPREAD)
            s += cs / len(SPREAD)
        return (1 - p) * v, (1 - p) * s

    def monster(self, coord, hp, fights, shop_seen):
        table = self.t["weak"] if fights < self.weak_rooms else self.t["regular"]
        return self.fight(table, coord, hp, fights, shop_seen, self.w.early_card if fights < EARLY_CARDS else self.w.card)

    def bonus(self, coord, hp, fights, shop_seen, reward : float) -> tuple[float, float]:
        cv, cs = self.next(coord, hp, fights, shop_seen)
        return cv + reward * self.scale * cs, cs

    def shop(self, coord, hp, fights, shop_seen):
        if shop_seen:
            return self.next(coord, hp, fights, True)
        gold = self.gold + GOLD_PER_FLOOR * max(0, coord[1] - self.here - 1)
        return self.bonus(coord, hp, fights, True, self.w.shop_per_100_gold * gold / 100.0)

    def _value(self, coord, hp, fights, shop_seen) -> tuple[float, float]:
        kind = node_kind((self.nodes.get(coord) or {}).get("type"))
        if kind == "boss":
            p, _ = self.t["boss"].at(min(hp, int(self.w.boss_hp_cap * self.max_hp)))
            return 1 - p, 1 - p
        if kind == "combat":
            return self.monster(coord, hp, fights, shop_seen)
        if kind == "elite":
            return self.fight(self.t["elite"], coord, hp, fights, shop_seen, self.w.relic + self.w.card)
        if kind == "rest":
            heal = self.next(coord, min(self.max_hp, hp + self.heal), fights, shop_seen)
            up = self.bonus(coord, hp, fights, shop_seen, self.w.upgrade)
            return max(heal, up, key=lambda vs: vs[0])
        if kind == "treasure":
            return self.bonus(coord, hp, fights, shop_seen, self.w.relic)
        if kind == "shop":
            return self.shop(coord, hp, fights, shop_seen)
        if kind == "unknown":
            parts = {"combat": self.monster(coord, hp, fights, shop_seen), "shop": self.shop(coord, hp, fights, shop_seen),
                     "treasure": self.bonus(coord, hp, fights, shop_seen, self.w.relic), "event": self.bonus(coord, hp, fights, shop_seen, self.w.event)}
            return sum(UNKNOWN_ODDS[k] * parts[k][0] for k in parts), sum(UNKNOWN_ODDS[k] * parts[k][1] for k in parts)
        return self.next(coord, hp, fights, shop_seen)


def main():
    ap = argparse.ArgumentParser(description="Fit the smart path's fight tables on self-play runs.")
    ap.add_argument("--runs", nargs="+", required=True, help="self-play suite folders under data/selfplay")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    from agents.selfplay.suite import OUT_ROOT
    fights = [f for r in a.runs for line in gzip.open(OUT_ROOT / r / "runs.jsonl.gz") for f in json.loads(line)["fight_log"] if not f.get("error")]
    t = FightTables.fit(fights)
    out = Path(a.out) if a.out else default_path()
    t.save(out)
    for (act, kind), f in sorted(t.table.items()):
        print(act, kind.ljust(8), "n=%5d" % f.n, " ".join("hp%d: p=%.3f hl=%.1f" % (h, *f.at(h)) for h in (20, 50, 80)), "sd=%.1f" % f.sd)
    print("saved", out)


if __name__ == "__main__":
    main()
