"""Walks through the rest of the campaign on the engine's run simulator, with every fight settled by the distilled net: what a choice is worth to the run.

A walk (deck_eval.route_sim.RouteSimulator underneath) plays the rooms ahead with the engine's own room handlers, so rewards, relic hooks, rest sites, shops
(Membership Card's prices), events and act changes (the heal) are the game's, from the run as it stands (deck, relics, potions, gold, HP). The rooms ahead:
  this act   the route the smart planner would follow from the node it chose last (greedy on its values), ending at the boss
  later acts a route a logged self-play run took through that act (data/distill/act_routes.json, from runs played by the same planner)
Hidden things (the act's normal encounters, the elites after the ones fought, later acts' bosses and rooms, the relic bag, events) are drawn from the walk's seed.
Decisions inside a walk are route_sim.WalkAgent's stand-in (rest when hurt else smith, random event options, spend all gold in shops, rarest card rewards).

A fight is not played: turn 1 is set up (aligned shuffle, start-of-combat relics) and the net's value heads give P(win) and the HP it ends on if won. The walk
goes on as if won at that HP, multiplying P(win) up, so a walk's value is P(the run is won) along it, smooth instead of a sampled death. Potions are
taken as drunk in elites and bosses (the belt empties), kept through hallway fights. A death outside fights (an event) ends the walk at 0.

Every option of a decision plays the same walk seeds, so their difference is the option's. evaluate() -> mean P(win) per option and the paired SE.

  python -m agents.distill.walks --routes h2h_n4card1 h2h_n4card2       -> data/distill/act_routes.json"""
from __future__ import annotations

import argparse
import copy
import functools
import json
import math
import random

import numpy as np

from agents.deck_eval.config import DEFAULT
from agents.deck_eval.elite_odds import elite_sequence
from agents.deck_eval.route_sim import RouteSimulator, Walk
from agents.distill.encode import encode_state
from agents.distill.net import MODELS
from agents.sts2_MCTS import outcome_score
from sts2_lite.campaign.combat import carry_back, start_fight
from sts2_lite.campaign.simulator import RunOver
from sts2_lite.encounters import ACTS, ENCOUNTERS, generate_rooms
from sts2_lite.encounters.acts import SHARED_EVENTS
from sts2_lite.relic.bag import RelicGrabBag
from sts2_lite.run import Hidden, RunState

ROUTES = MODELS.parent / "act_routes.json"
STEP = {"Monster": "combat", "Elite": "elite", "Boss": "boss", "RestSite": "rest", "Shop": "shop", "Treasure": "treasure", "Unknown": "unknown"}
ACT_IDS_LATER = {2: "HIVE", 3: "GLORY"}
P_MIN = 1e-3
FIRST_ACTS = ("OVERGROWTH", "UNDERDOCKS")


def steps_of(types : list[str], act : int, combats_before : int = 0) -> list[str]:
    """Room types ("Monster", "RestSite", ...) -> route_sim steps; the act's first combats are its weak ones."""
    from agents.deck_eval.fight_pool import WEAK_FIGHTS
    weak, out = max(0, WEAK_FIGHTS.get(act, 2) - combats_before), []
    for t in types:
        s = STEP.get(t)
        if s == "combat":
            out.append("weak" if weak > 0 else "normal")
            weak -= 1
        elif s:
            out.append(s)
    if not out or out[-1] != "boss":
        out.append("boss")
    return out


@functools.lru_cache(maxsize=1)
def act_routes() -> dict[int, list[list[str]]]:
    return {int(k): v for k, v in json.loads(ROUTES.read_text()).items()}


def planned_types(planner, hp : int) -> list[str] | None:
    """The room types after the node the smart planner chose last, following its best child each step (to the end of the map)."""
    at = getattr(planner, "at", None)
    if not at:
        return None
    search, coord, fights, shop_seen = at
    nodes, out = search.nodes, []
    while True:
        children = [tuple(c) for c in (nodes.get(coord) or {}).get("children") or []]
        if not children:
            return out
        coord = max(children, key=lambda c: search.value(c, hp, fights, shop_seen)[0])
        out.append((nodes.get(coord) or {}).get("type"))


class NetRouteSimulator(RouteSimulator):
    """RouteSimulator with the net's fights, through every act left; `opening(sim)` changes the run first (the option under test)."""

    def __init__(self, run : RunState, walk : Walk, net, opening=None):
        super().__init__(run, walk, None, None, scoring=DEFAULT)
        self.net, self.opening_fn, self.logp, self.alive = net, opening, 0.0, []       # alive: P(still alive) after each fight

    def fight(self, encounter, room : str, final : bool = False, variant=None, turn_limit=None) -> bool:
        r = self.run_state
        sim = start_fight(r, encounter.id, room.lower(), self.game, final_fight=final, variant=variant, aligned_shuffle=self.walk.seed * 1000 + self.fights)
        self.fights += 1
        cs = sim.combat_state
        p, _, hp = self.net.value(self.net.embed(*encode_state(cs)), np.array([cs.player.current_hp, cs.player.max_hp, outcome_score.expected_total_hp(cs)], np.float32))
        self.logp += math.log(max(float(p), P_MIN))
        self.alive.append(math.exp(self.logp))
        cs.player.current_hp = int(np.clip(round(float(hp)), 1, cs.player.max_hp))
        for e in cs.enemies:
            e.current_hp = 0
        if room in ("Elite", "Boss"):
            cs.player.potions = []
        carry_back(r, sim)
        self.took_damage = True
        return True

    def later_act(self) -> list[str]:
        RouteSimulator.next_act(self)            # the heal, the act's rooms, boss and events drawn from the walk's seed
        act = self.run_state.act
        routes = act_routes().get(act) or [[]]
        return steps_of(random.Random(f"{self.walk.seed}/route/{act}").choice(routes), act)

    def value(self) -> float:
        return self.values()[0]

    def values(self) -> tuple[float, float, float]:
        """(P(the run is won), log of it, the expected fights won along the walk); a death outside fights: (0, log P_MIN per fight left, fights so far)."""
        p, lp, ef = self._play(), self.logp, float(sum(self.alive))
        return p, (lp if p > 0 else lp + math.log(P_MIN) * 10), ef

    def _play(self) -> float:
        r = self.run_state
        try:
            if self.opening_fn is not None:
                self.reseed("opening")
                self.opening_fn(self)
                self.take_offers()
            for i, step in enumerate(self.walk.steps):
                self.play_room(step, i)
            while r.act < 3:
                for i, step in enumerate(self.later_act()):
                    self.play_room(step, f"a{r.act}/{i}")
        except RunOver:
            return 0.0
        return 0.0 if r.dead else math.exp(self.logp)


class Walker:
    """The walks of one decision: the run as it is now (no hidden part of it), the rooms ahead, `n` seeds."""

    def __init__(self, net, run_state, planner, rooms_log : list[dict], fight_log : list[dict], n : int = 24, seed : int = 0):
        r = run_state
        self.net, self.n, self.seed = net, n, seed
        self.player = {"hp": r.hp, "max_hp": r.max_hp, "gold": r.gold, "relics": copy.deepcopy(r.relics), "potions": copy.deepcopy([p for p in r.potions if p]),
                       "potion_slots": r.potion_slots}
        self.deck, self.act, self.act_id, self.boss, self.floor, self.asc = copy.deepcopy(r.deck), r.act, r.act_id, r.boss, r.floor, r.ascension
        self.character = getattr(r, "character", "IRONCLAD")
        this_act = [x for x in rooms_log if x.get("act") == r.act]
        self.combats = sum(x.get("room") == "Monster" for x in this_act)
        self.elites = [f["encounter"] for f in fight_log if f.get("kind") == "Elite" and (f.get("before") or {}).get("act") == r.act]
        types = planned_types(planner, r.hp)
        if types is None:
            routes = act_routes().get(r.act) or [[]]
            types = random.Random(seed).choice(routes)[len(this_act):]
        self.steps = steps_of(types, r.act, self.combats)

    def walk(self, i : int) -> Walk:
        wseed = self.seed * 100003 + i
        rng = random.Random(wseed)
        act_id = self.act_id or rng.choice(FIRST_ACTS)          # unknown before the first map (Neow, live): either act 1
        rooms = generate_rooms(ACTS[act_id], rng, ascension=self.asc, last_act=self.act == 3)
        if self.boss in ENCOUNTERS:
            rooms.boss = ENCOUNTERS[self.boss]
        rooms.elite = elite_sequence(act_id, [e for e in self.elites if e], rng)
        return Walk(wseed, self.steps, self.act, act_id, rooms, self.combats, len(self.elites), self.floor, {1: 0.8, 2: 0.5, 3: 0.3}.get(self.act, 0.3), self.asc)

    def run_for(self, walk : Walk) -> RunState:
        run = RunState.from_player(self.player, self.deck, act=self.act, floor=self.floor, ascension=self.asc)
        run.character = self.character
        run.act_id, run.boss = walk.act_id, (self.boss if self.boss in ENCOUNTERS else walk.rooms.boss.id)
        h = Hidden()
        h.rooms, h.normal_fought, h.elite_fought = walk.rooms, walk.normal_fought, walk.elite_fought
        h.relic_bag = RelicGrabBag(random.Random(walk.seed), self.character)
        for relic in run.relics:
            h.relic_bag.remove(relic.get("id"))
        h.events, h.events_visited = list(ACTS[walk.act_id].events + SHARED_EVENTS), 0
        random.Random(walk.seed + 1).shuffle(h.events)
        run.hidden = h
        return run

    def evaluate(self, openings : list) -> tuple[np.ndarray, np.ndarray]:
        """openings[0] is usually None (no change). -> (mean P(win) per opening, SE of each one's difference from openings[0])."""
        v = self.values(openings)[..., 0]
        d = v - v[:, :1]
        return v.mean(axis=0), d.std(axis=0, ddof=1) / math.sqrt(self.n) if self.n > 1 else np.zeros(len(openings))

    def values(self, openings : list) -> np.ndarray:
        """[walk, opening, (P(win), log P(win), expected fights won)]."""
        v = np.zeros((self.n, len(openings), 3))
        for i in range(self.n):
            w = self.walk(i)
            for j, op in enumerate(openings):
                v[i, j] = NetRouteSimulator(self.run_for(w), w, self.net, op).values()
        return v


def main():
    from agents.distill.preview import _runs
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--routes", nargs="+", required=True, help="self-play folders whose runs' routes to keep")
    args = ap.parse_args()
    out = {1: [], 2: [], 3: []}
    for name in args.routes:
        for r in _runs(name):
            by = {}
            for s in r["rooms"]:
                by.setdefault(s["act"], []).append(s.get("room"))
            acts_done = {f["before"]["act"] for f in r.get("fight_log") or [] if f["kind"] == "Boss" and f["won"]}
            for a, types in by.items():
                if a in acts_done and a in out:          # a whole act, through its boss
                    out[a].append(types)
    ROUTES.write_text(json.dumps(out))
    print({a: len(v) for a, v in out.items()}, "->", ROUTES)


if __name__ == "__main__":
    main()
