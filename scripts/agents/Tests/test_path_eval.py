from __future__ import annotations
import random

from agents.decision import MAP, Decision, Option
from dataclasses import replace

from agents.strategy.path_eval import PATH_WEIGHTS, Fight, FightTables, SmartPlanner

SNAP = {"act": 1, "floor": 1, "ascension": 0, "boss": "B", "hp": 80, "max_hp": 80, "gold": 0, "deck": [], "relics": [], "potions": []}


def tables(elite_hl=12.0, boss_b=-6.0):
    fight = lambda a, b, c, sd=0.0: Fight(a, b, c, 0.0, sd)
    return FightTables({(1, "weak"): fight(-6, 0, 2), (1, "regular"): fight(-6, 0, 5), (1, "elite"): fight(-2, -6, elite_hl, 5),
                        (1, "boss"): fight(2.5, boss_b, 30)})


def fork(first_hp=80):
    """Two branches from the start: an elite or a monster, then a rest site, then the boss."""
    nodes = [{"col": 0, "row": 1, "type": "Elite", "children": [[0, 2]]}, {"col": 1, "row": 1, "type": "Monster", "children": [[0, 2]]},
             {"col": 0, "row": 2, "type": "RestSite", "children": [[0, 3]]}, {"col": 0, "row": 3, "type": "Boss", "children": []}]
    opts = [Option(n["type"], {"action": "choose_map_node", "index": i}, {"index": i, "type": n["type"], "col": n["col"], "row": n["row"]}) for i, n in enumerate(nodes[:2])]
    return Decision(MAP, {"nodes": nodes, "visited": [], "current_position": None, "context": {"act": 1}, "boss": {"encounter": "B"}}, opts), dict(SNAP, hp=first_hp)


def test_it_takes_the_elite_when_healthy_and_the_monster_when_hurt():
    d, snap = fork()
    assert SmartPlanner(tables()).choose(d, snap).label == "Elite"
    d, snap = fork(first_hp=15)
    assert SmartPlanner(tables()).choose(d, snap).label == "Monster"


def test_a_harder_elite_is_left_alone():
    d, snap = fork()
    assert SmartPlanner(tables(elite_hl=70.0)).choose(d, snap).label == "Monster"


def test_the_tables_fit_the_risk_falling_with_hp():
    r = random.Random(0)
    fights = []
    for _ in range(4000):
        hp = r.randint(10, 80)
        p = 1 / (1 + 2.718 ** -(1.0 - 4.0 * hp / 80))
        won = r.random() > p
        fights.append({"kind": "Elite", "encounter": "X_ELITE", "before": {"act": 1, "hp": hp}, "won": won, "hp_after": hp - (10 + r.gauss(0, 3)) if won else 0})
    f = FightTables.fit(fights).get(1, "elite")
    assert abs(f.a - 1.0) < 0.4 and abs(f.b + 4.0) < 0.6 and abs(f.at(40)[1] - 10) < 1 and abs(f.sd - 3) < 0.5


def test_the_rest_site_heals_before_the_boss_when_hurt_and_upgrades_when_full():
    nodes = [{"col": 0, "row": 1, "type": "RestSite", "children": [[0, 2]]}, {"col": 0, "row": 2, "type": "Boss", "children": []}]
    opt = Option("RestSite", {"action": "choose_map_node", "index": 0}, {"index": 0, "type": "RestSite", "col": 0, "row": 1})
    d = Decision(MAP, {"nodes": nodes, "visited": [], "current_position": None, "context": {"act": 1}, "boss": {"encounter": "B"}}, [opt])
    p = SmartPlanner(tables())
    assert p.rest(40) is None                       # no map choice yet
    p.choose(d, dict(SNAP, hp=50))
    assert p.rest(50) == "HEAL" and p.rest(80) == "SMITH"


def test_a_rest_site_tie_upgrades():
    """Heal now and upgrade at the next rest site, or the other way round, with no fight between: worth the same. The tie upgrades now (live run, act 3,
    76/80 healed on a tie: heal 0.5548 smith 0.5548)."""
    class Tied:
        heal, max_hp, nodes = 24, 80, {(0, 1): {"type": "RestSite"}}
        def next(self, *a):
            return 0.5548, 0.5
        def bonus(self, *a):
            return 0.5548, 0.5
    p = SmartPlanner(tables())
    p.at = (Tied(), (0, 1), 0, False)
    assert p.rest(76) == "SMITH"


def test_with_a_boss_hp_cap_hp_above_it_is_spent_on_an_upgrade():
    nodes = [{"col": 0, "row": 1, "type": "RestSite", "children": [[0, 2]]}, {"col": 0, "row": 2, "type": "Boss", "children": []}]
    opt = Option("RestSite", {"action": "choose_map_node", "index": 0}, {"index": 0, "type": "RestSite", "col": 0, "row": 1})
    d = Decision(MAP, {"nodes": nodes, "visited": [], "current_position": None, "context": {"act": 1}, "boss": {"encounter": "B"}}, [opt])
    full, capped = SmartPlanner(tables()), SmartPlanner(tables(), replace(PATH_WEIGHTS, boss_hp_cap=0.6))
    for p in (full, capped):
        p.choose(d, dict(SNAP, hp=50))
    assert full.rest(50) == "HEAL" and capped.rest(50) == "SMITH"       # 50 of 80 is above the cap (48): healing buys nothing
    assert capped.rest(30) == "HEAL"


def test_paths_with_extras_parse_and_bad_ones_are_refused():
    import pytest
    from agents.selfplay.run import parse_path
    assert parse_path("smart+rest+upgrade") == ("smart", {"rest", "upgrade"}) and parse_path("score+upgrade") == ("score", {"upgrade"})
    for bad in ("score+rest", "smart+greedy", "fast"):
        with pytest.raises(ValueError):
            parse_path(bad)


def test_each_boss_gets_its_own_risk_on_the_act_slope():
    r = random.Random(1)
    fights = []
    for enc, a in (("EASY_BOSS", -1.0), ("HARD_BOSS", 2.0)):
        for _ in range(3000):
            hp = r.randint(10, 80)
            won = r.random() > 1 / (1 + 2.718 ** -(a - 3.0 * hp / 80))
            fights.append({"kind": "Boss", "encounter": enc, "before": {"act": 2, "hp": hp}, "won": won, "hp_after": hp - 20 if won else 0})
    t = FightTables.fit(fights)
    easy, hard = t.boss(2, "EASY_BOSS"), t.boss(2, "HARD_BOSS")
    assert abs(easy.a + 1.0) < 0.4 and abs(hard.a - 2.0) < 0.4 and easy.b == hard.b
    assert t.boss(2, "UNSEEN_BOSS") is t.get(2, "boss")
