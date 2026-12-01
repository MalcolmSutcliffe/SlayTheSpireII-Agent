"""The card picks the search plans for a move that asks for some (Survivor's discard). Run from scripts/."""
from __future__ import annotations
from sts2_lite.card import Card, CardId
from sts2_lite.Tests.card.test_card import make_state

from agents.sts2_MCTS.MCTS import sts2_MCTS
from agents.sts2_MCTS.params import SearchConfig


def gen(card_id):
    return Card.create_generated(card_id, False)


def test_survivor_plans_the_card_it_discards():
    cs = make_state([gen(CardId.SURVIVOR), gen(CardId.STRIKE_SILENT), gen(CardId.NEUTRALIZE)], enemy_count=1, enemy_hp=100)
    mcts = sts2_MCTS()
    mcts.monte_carlo_tree_search(cs, SearchConfig(time_budget=1.0))
    plan = mcts._planned_choices({"action": "play_card", "card_index": 0, "target": 0})
    assert len(plan) == 1 and plan[0]["pile"] == "hand" and plan[0]["id"] in ("STRIKE_SILENT", "NEUTRALIZE") and plan[0]["upgraded"] is False

def test_a_move_without_a_choice_plans_nothing():
    cs = make_state([gen(CardId.STRIKE_SILENT)], enemy_count=1, enemy_hp=100)
    move, stats = sts2_MCTS().monte_carlo_tree_search(cs, SearchConfig(time_budget=0.5))
    assert stats["plan"] == []
