"""The self-play agent against the live game: the same choices as a self-play suite run (selfplay/run.py SelfPlayAgent), with the run it reads kept from
the live screens instead of the engine's run simulator.

    python -m agent_runner.auto --agent selfplay --characters IRONCLAD --no-heal --runs 5

Defaults (env STS2_LIVE_CHOOSER, STS2_LIVE_PATH, STS2_LIVE_PILOT change them): chooser net:n4:1, path smart+rest+potions+walkshop+walkevent+v2 (rest
tables refit on the current agent), pilot mcts:200:a1,2,4@n4,pw=1,vm=0.3,po,ng (200/400/800 sims in acts 1/2/3; the potion gate reads the fight from the net:
the rollout gate opens on near-pure rollouts once only end_turn is left, then searches the full budget and drinks for nothing). What SelfPlayAgent reads of its sim:
  run_state     the run as the last screen showed it (deck, relics, potions, hp, gold) plus the act, its model and boss from the last map screen
  rooms         one entry per map node chosen ({act, room}), fight_log one per fight ({kind, encounter, before: {act}}: the elites met say which come next)
  ancient_offer the relics an ancient's screen offers (by their titles, ancient_chooser.resolve), for +walkevent
Picks, shops and events are logged as in a suite run and written to agent.json in the run's folder after every decision."""
from __future__ import annotations

import json
import os
import random
from pathlib import Path
from types import SimpleNamespace

from agents.decision import EVENT, MAP
from agents.route import node_kind
from agents.selfplay.choosers import Counts, Explorer, make_chooser
from agents.selfplay.run import SelfPlayAgent, parse_path, parse_pilot
from sts2_lite.run import RunState

CHOOSER = os.environ.get("STS2_LIVE_CHOOSER", "net:n4:1")
PATH = os.environ.get("STS2_LIVE_PATH", "smart+rest+potions+walkshop+walkevent+v2")
PILOT = os.environ.get("STS2_LIVE_PILOT", "mcts:200:a1,2,4@n4,pw=1,vm=0.3,po,ng")
ROOM = {"combat": "Monster", "elite": "Elite", "boss": "Boss", "rest": "RestSite", "shop": "Shop", "treasure": "Treasure", "unknown": "Unknown"}
LATER_ACTS = {2: "HIVE", 3: "GLORY"}


class LiveRun:
    """What SelfPlayAgent reads of `self.sim`, from the live screens."""

    def __init__(self, seed : int, ascension : int = 0):
        self.run_seed, self.ascension = seed, ascension
        self.rooms, self.picks, self.shops, self.events, self.fight_log = [], [], [], [], []
        self.ancient_offer = ()
        self.player, self.act, self.floor, self.act_model, self.boss = {}, 1, 0, None, None
        self.position, self.rows = (0, 0), 15
        self.character = "IRONCLAD"

    def observe(self, state : dict):
        ctx = state.get("context") or state.get("run") or {}
        self.act = int(ctx.get("act") or self.act)
        self.floor = int(ctx.get("floor") or self.floor)
        if state.get("player"):
            self.player = state["player"]
            if self.player.get("character"):
                from sts2_lite.character import character_of_title
                self.character = character_of_title(self.player["character"])
        if ctx.get("act_model") or ctx.get("boss"):         # every screen (bridge's run block): Neow already knows the act and its boss
            from agents.deck_eval.boss_spawner import normalize_boss_id
            self.act_model = ctx.get("act_model") or self.act_model
            self.boss = normalize_boss_id(ctx["boss"]) if ctx.get("boss") else self.boss
        if state.get("nodes"):                      # a map screen: the act's model, boss and size
            from agents.deck_eval.boss_spawner import normalize_boss_id
            self.act_model = state.get("act_model") or self.act_model
            boss = (state.get("boss") or {}).get("encounter")
            self.boss = normalize_boss_id(boss) if boss else self.boss
            self.rows = max(int(n.get("row") or 0) for n in state["nodes"]) + 1
            pos = state.get("current_position") or {}
            if pos.get("row") is not None:
                self.position = (pos.get("col"), pos["row"])

    @property
    def act_id(self) -> str | None:
        if self.act in LATER_ACTS:
            return LATER_ACTS[self.act]
        from agents.distill.path_net import act_of_boss
        a = act_of_boss(self.boss) if self.boss else None
        return a.id if a is not None else self.act_model

    @property
    def run_state(self) -> RunState:
        p = self.player
        r = RunState.from_player(p, p.get("deck") or [], act=self.act, floor=self.floor, ascension=self.ascension)
        r.act_id, r.boss, r.character = self.act_id, self.boss, self.character
        r.position, r.map = self.position, SimpleNamespace(rows=self.rows)        # potion_price.fights_before_boss
        return r

    def record(self) -> dict:
        return {"seed": self.run_seed, "rooms": self.rooms, "picks": self.picks, "shops": self.shops, "events": self.events, "fight_log": self.fight_log}


class LiveSelfPlayAgent(SelfPlayAgent):
    name = "self-play agent (live)"
    keeps_record = True          # agent_runner.auto passes out= (the run folder's agent.json)

    def __init__(self, chooser : str = CHOOSER, path : str = PATH, pilot : str = PILOT, seed : int | None = None, ascension : int = 0, out : Path | None = None):
        seed = random.randrange(10**6) if seed is None else seed
        self.live = LiveRun(seed, ascension)
        explorer = Explorer(make_chooser(chooser, f"{seed}/chooser"), Counts(), 0.0, 0.0, f"{seed}/explore")
        super().__init__(explorer, self.live, seed, path)
        self.pilot, extras = parse_pilot(pilot), parse_path(path)[1]
        self.priced_potions, self.boss_win_only = "potions" in extras, "bosswin" in extras
        self.out, self.room_kind, self.fight_at = out, None, None
        from agents.sts2_MCTS.MCTS import sts2_MCTS
        self._mcts = sts2_MCTS()
        print(f"live self-play agent: chooser {chooser}, path {path}, pilot {pilot}, seed {seed}")

    # ------------------------------------------------------------------ screens
    def get_decision(self, decision):
        self.live.observe(decision.state)
        if decision.kind == EVENT:
            self._note_ancient(decision)
        choice = super().get_decision(decision)
        if decision.kind == MAP:
            kind = node_kind((choice.data or {}).get("type"))
            self.room_kind = ROOM.get(kind, "Unknown")
            self.live.rooms.append({"act": self.live.act, "floor": self.live.floor, "room": self.room_kind, "hp": self.live.player.get("hp"),
                                    "gold": self.live.player.get("gold")})
        self._save()
        return choice

    def _get_rest_decision(self, decision):
        choice = super()._get_rest_decision(decision)
        values = getattr(self.smart, "rest_values", None) if self.smart_rest else None
        if values is not None and (choice.data or {}).get("id") in ("HEAL", "SMITH"):
            print(f"rest planner: heal {values[0]:.4f} smith {values[1]:.4f} at {decision.player.get('hp')}/{decision.player.get('max_hp')} -> {choice.label}", flush=True)
            self.smart.rest_values = None
        return choice

    def _note_ancient(self, decision):
        """An ancient's screen: its relics as AncientOptions (by the titles), so +walkevent takes each the engine's way; () on any other screen."""
        from agents.deck_eval.ancient_chooser import known_relics, resolve
        from sts2_lite.campaign import ancients
        event_id = decision.state.get("event_id")
        self.live.ancient_offer = ()
        if event_id not in ancients.GENERATORS:
            return
        options = [o for o in decision.options if not (o.data or {}).get("is_locked")] or decision.options
        if len(options) < 2:
            return
        names = getattr(self, "_relic_names", None) or known_relics()
        self._relic_names = names
        plans = [resolve(o.label, event_id, names) for o in options]
        if None in plans:
            print(f"ancient {event_id}: a relic the engine does not know ({[o.label for o, p in zip(options, plans) if p is None]}) -> event rule")
            return
        by_index = {}
        for i, (o, p) in enumerate(zip(options, plans)):
            by_index[(o.data or {}).get("index", i)] = p.option()
        self.live.ancient_offer = (event_id, by_index)

    # ------------------------------------------------------------------ fights
    def get_combat_action(self, combat_state, time_budget=None):
        from sts2_lite.combat import CombatSimulator
        self._note_fight(combat_state)
        actions = CombatSimulator(combat_state).get_available_actions()
        if len(actions) == 1:
            return actions[0]
        action, _ = self._mcts.monte_carlo_tree_search(combat_state, self._search_config(combat_state))
        return action

    def _note_fight(self, cs):
        key = (self.live.act, self.live.floor)
        if key == self.fight_at:
            return
        self.fight_at = key
        kind = self.room_kind if self.room_kind in ("Monster", "Elite", "Boss") else "Monster"
        encounter = None
        if kind == "Elite":
            from agents.deck_eval.elite_odds import identify
            encounter = identify(self.live.act_id, [e.enemy_id for e in cs.enemies])
        self.live.fight_log.append({"kind": kind, "encounter": encounter, "before": {"act": self.live.act, "floor": self.live.floor, "hp": cs.player.current_hp},
                                    "enemies": [e.enemy_id for e in cs.enemies]})

    def _search_config(self, cs):
        # the pilot's config leaves out the paired and order checks (self-play saves their time); live play keeps them: the tree cannot tell orders a few HP
        # apart (Rage, Vulnerable or Strength after the attacks), the order check replays them under the same scenarios
        from agents.sts2_MCTS.params import SearchConfig
        full = SearchConfig()
        config = self.pilot.search_config(self.live.act).tuned(paired_scenarios=full.paired_scenarios, order_check=full.order_check,
                                                                check_workers=full.check_workers)
        boss = self.room_kind == "Boss"
        if self.boss_win_only and boss and self.live.act < 3:
            config = config.tuned(hp_weight=0.0)
        if not self.priced_potions or not self.live.player.get("deck"):     # a run taken over mid-fight: no run screen read yet to price a potion by
            return config
        from agents.strategy.potion_price import fights_before_boss, potion_price
        r = self.live.run_state
        return config.tuned(potion_min_gain_hp=max(config.potions.potion_min_gain_hp,
                                                   potion_price(len(cs.player.potions), r.potion_slots, fights_before_boss(r, boss), cs.final_fight)))

    def _save(self):
        if self.out is not None:
            try:
                self.out.write_text(json.dumps(self.live.record()))
            except OSError:
                pass
