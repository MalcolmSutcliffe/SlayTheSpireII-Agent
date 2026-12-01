"""Potion swaps on a full belt, priced by the net (agents/potion_swap.py), and their wiring into the self-play agent's rewards screen."""
from __future__ import annotations
import numpy as np

from agents.decision import Decision, Option, REWARDS, potion_options
from agents.potion_swap import NetSwap


class FakeNet:
    """One boss target; a belt's cost is minus the sum of its potions' worth."""
    def __init__(self, worth):
        self.worth = worth

    def costs(self, snap, variants):
        cost = lambda v: -sum(self.worth.get(p, 0) for p in v["potions"])
        return np.array([[cost(snap)] + [cost(v) for v in variants]]), [(snap, "BOSS", "Boss", 1.0, False)]


def potion(slot, id):
    return {"id": id, "name": id.title(), "slot": slot}

def screen(belt, offered, hp=80, max_hp=80):
    items = [{"index": i, "type": "potion", "potion_id": o, "description": o} for i, o in enumerate(offered)]
    state = {"items": items, "player": {"potions": belt, "potion_slots": len(belt), "open_potion_slots": 0, "hp": hp, "max_hp": max_hp}}
    return Decision(REWARDS, state, [Option("proceed", {"action": "proceed"})] + potion_options(state))

SNAP = {"deck": [], "relics": [], "potions": []}


def test_swaps_the_worst_potion_for_a_better_one():
    sw = NetSwap(FakeNet({"FIRE_POTION": 5, "BLOCK_POTION": 2, "DEXTERITY_POTION": 8}))
    opt = sw.choose(screen([potion(0, "FIRE_POTION"), potion(1, "BLOCK_POTION")], ["DEXTERITY_POTION"]), SNAP)
    assert opt.action == {"action": "discard_potion", "slot": 1, "potion_id": "BLOCK_POTION"} and sw.wanted == "DEXTERITY_POTION"

def test_keeps_the_belt_when_the_gain_is_small():
    sw = NetSwap(FakeNet({"FIRE_POTION": 5, "BLOCK_POTION": 4, "SPEED_POTION": 5}))
    assert sw.choose(screen([potion(0, "FIRE_POTION"), potion(1, "BLOCK_POTION")], ["SPEED_POTION"]), SNAP) is None

def test_fruit_juice_always_gets_a_slot():
    sw = NetSwap(FakeNet({"FIRE_POTION": 5, "BLOCK_POTION": 4}))
    opt = sw.choose(screen([potion(0, "FIRE_POTION"), potion(1, "BLOCK_POTION")], ["FRUIT_JUICE"]), SNAP)
    assert opt.action["action"] == "discard_potion" and opt.action["slot"] == 1

def test_a_blood_potion_is_drunk_when_hurt_and_thrown_away_at_full_hp():
    worth = {"FIRE_POTION": 9, "BLOOD_POTION": 4, "STRENGTH_POTION": 5}
    belt = [potion(0, "FIRE_POTION"), potion(1, "BLOOD_POTION")]
    assert NetSwap(FakeNet(worth)).choose(screen(belt, ["STRENGTH_POTION"], hp=50), SNAP).action["action"] == "use_potion"      # +1 HP swap, +16 heal
    assert NetSwap(FakeNet(worth)).choose(screen(belt, ["STRENGTH_POTION"], hp=80), SNAP) is None                              # +1 HP: not worth it

def test_the_rewards_screen_claims_the_potion_the_slot_was_made_for():
    from agents.selfplay.run import SelfPlayAgent
    agent = SelfPlayAgent.__new__(SelfPlayAgent)
    agent.swapper = NetSwap(FakeNet({}))
    agent.swapper.wanted = "DEXTERITY_POTION"
    items = [{"index": 0, "type": "potion", "potion_id": "WEAK_POTION"}, {"index": 1, "type": "potion", "potion_id": "DEXTERITY_POTION"}]
    claims = [Option(i["potion_id"], {"action": "claim_reward", "index": i["index"]}, i) for i in items]
    state = {"items": items, "player": {"potions": [potion(0, "FIRE_POTION")], "open_potion_slots": 1}}
    d = Decision(REWARDS, state, claims + potion_options(state))
    assert agent._get_rewards_decision(d).action == {"action": "claim_reward", "index": 1}

def test_no_potion_actions_on_the_screen_means_no_swap():
    from agents.selfplay.run import SelfPlayAgent
    agent = SelfPlayAgent.__new__(SelfPlayAgent)
    d = screen([potion(0, "FIRE_POTION")], ["DEXTERITY_POTION"])
    d = Decision(REWARDS, d.state, [o for o in d.options if o.name == "proceed"])
    assert agent._get_rewards_decision(d).name == "proceed"


def test_a_removal_takes_the_plain_copy_not_the_enchanted_one():
    from agents.selfplay.run import SelfPlayAgent
    from agents.deck_eval.route_sim import WalkAgent
    cards = [{"id": "STRIKE_IRONCLAD", "type": "Attack", "enchantment": {"id": "SHARP"}}, {"id": "STRIKE_IRONCLAD", "type": "Attack", "enchantment": None},
             {"id": "DEFEND_IRONCLAD", "type": "Skill"}]
    picks = [Option(c["id"], {"action": "select_card", "index": i}, c) for i, c in enumerate(cards)]
    d = Decision("card_select", {"screen_type": "remove", "player": {}}, picks)
    agent = SelfPlayAgent.__new__(SelfPlayAgent)
    agent.shopper, agent.to_remove = object(), "STRIKE_IRONCLAD"
    assert agent._get_card_select_decision(d).action["index"] == 1
    walk = WalkAgent.__new__(WalkAgent)
    assert WalkAgent._get_card_select_decision(walk, d).action["index"] == 1
