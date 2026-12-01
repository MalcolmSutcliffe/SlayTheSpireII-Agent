from __future__ import annotations
from agents.strategy.potion_price import POTION_BOSS_HP, potion_price


def test_a_full_belt_with_fights_ahead_makes_a_potion_cheap():
    assert potion_price(3, 3, 6) < 0.1 * POTION_BOSS_HP


def test_a_potion_with_no_fight_to_replace_it_costs_its_boss_value():
    assert potion_price(1, 3, 0) == POTION_BOSS_HP


def test_more_room_on_the_belt_makes_a_potion_dearer_and_the_last_fight_free():
    assert potion_price(1, 3, 4) > potion_price(2, 3, 4) > potion_price(3, 3, 4)
    assert potion_price(1, 3, 0, final=True) == 0.0 and potion_price(0, 3, 0) == 0.0


def test_the_shop_fills_an_open_potion_slot_after_the_relic():
    from types import SimpleNamespace
    from agents.decision import Decision, Option
    from agents.selfplay.run import SelfPlayAgent
    agent = SelfPlayAgent.__new__(SelfPlayAgent)
    agent.shop_potions = True
    opts = [Option("buy", {"action": "shop_purchase"}, {"category": "card", "card_rarity": "Rare", "cost": 150, "index": 0}),
            Option("buy", {"action": "shop_purchase"}, {"category": "potion", "cost": 60, "index": 1}), Option("buy", {"action": "shop_purchase"}, {"category": "potion", "cost": 50, "index": 2}),
            Option("leave", {"action": "proceed"}, {})]
    d = lambda slots: Decision("shop", {"items": [], "player": {"deck": [], "open_potion_slots": slots}}, opts)
    assert agent._get_shop_decision(d(1)).data["cost"] == 50
    assert agent._get_shop_decision(d(0)).data["category"] == "card"
