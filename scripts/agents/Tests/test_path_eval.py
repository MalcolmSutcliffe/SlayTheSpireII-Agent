import random

from agents.decision import MAP, Decision, Option
from agents.strategy.path_eval import Fight, FightTables, SmartPlanner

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
