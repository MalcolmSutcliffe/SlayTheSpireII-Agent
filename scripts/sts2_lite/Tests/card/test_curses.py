from __future__ import annotations
import pytest
from sts2_lite.card import Card, CardId, CardType, CardKeyword, CURSE_CARDS, GENERATED_CARDS, ETERNAL_CARDS
from sts2_lite.combat import CombatSimulator
from sts2_lite.status import StatusId
from sts2_lite.Tests.card.test_card import make_card, make_state, TargetType


def curse(card_id):
    return Card.create(card_id)

def strike():
    return make_card(CardId.STRIKE_IRONCLAD, "Strike", CardType.Attack, 1, TargetType.AnyEnemy)

def defend():
    return make_card(CardId.DEFEND_IRONCLAD, "Defend", CardType.Skill, 1, TargetType.NONE)

def end_turn(hand):
    cs = make_state(hand, enemy_count=1)
    CombatSimulator(cs).end_turn()
    return cs


def test_every_curse_is_a_curse_type_and_generatable():
    assert len(CURSE_CARDS) == 18
    for cid in CURSE_CARDS:
        assert GENERATED_CARDS[cid]().type == CardType.Curse

@pytest.mark.parametrize("cid", sorted(CURSE_CARDS - {CardId.SPORE_MIND, CardId.ENTHRALLED}, key=lambda c: c.name))
def test_curses_are_unplayable_and_cost_nothing(cid):
    c = curse(cid)
    assert c.unplayable and c.is_unplayable and c.energy_cost == 0
    cs = make_state([c], enemy_count=1)
    assert not c.can_play_card(CombatSimulator(cs), 0)

def test_curses_cannot_be_upgraded():
    assert not curse(CardId.REGRET).is_upgradable

def test_canonical_keywords():
    kw = lambda cid: {k for k in curse(cid).keywords}
    assert CardKeyword.ETHEREAL in kw(CardId.CLUMSY)
    assert kw(CardId.ASCENDERS_BANE) >= {CardKeyword.ETHEREAL, CardKeyword.ETERNAL, CardKeyword.UNPLAYABLE}
    assert kw(CardId.POOR_SLEEP) >= {CardKeyword.RETAIN, CardKeyword.UNPLAYABLE}
    assert kw(CardId.WRITHE) >= {CardKeyword.INNATE, CardKeyword.UNPLAYABLE}
    assert kw(CardId.SPORE_MIND) == {CardKeyword.EXHAUST}
    assert CardKeyword.ETERNAL in kw(CardId.GREED) and CardKeyword.ETERNAL in kw(CardId.CURSE_OF_THE_BELL)

def test_from_dict_reads_curse_type():
    d = {"id": "WRITHE", "type": "Curse", "name": "Writhe", "can_play": False, "cost": "0", "is_upgraded": False,
         "target_type": "None", "description": "", "card_keywords": ["Unplayable", "Innate"]}
    c = Card.from_dict(d)
    assert c.type == CardType.Curse and c.unplayable and c.is_unplayable


# ---- end-of-turn effects
def test_regret_loses_one_hp_per_card_in_hand_including_itself():
    cs = end_turn([curse(CardId.REGRET), strike(), defend()])
    assert cs.player.current_hp == 50 - 3

def test_regret_ignores_block():
    cs = make_state([curse(CardId.REGRET), strike()], enemy_count=1)
    cs.player.block = 10
    CombatSimulator(cs).end_turn()
    assert cs.player.current_hp == 48 and cs.player.block == 0       # block drops at the next turn start

def test_regret_counts_the_hand_before_discard():
    cs = end_turn([curse(CardId.REGRET), curse(CardId.REGRET)])
    assert cs.player.current_hp == 50 - 2 - 2

def test_decay_deals_two_damage_and_block_absorbs_it():
    assert end_turn([curse(CardId.DECAY)]).player.current_hp == 48
    cs = make_state([curse(CardId.DECAY)], enemy_count=1)
    cs.player.block = 5
    CombatSimulator(cs).end_turn()
    assert cs.player.current_hp == 50

def test_two_decays_stack():
    assert end_turn([curse(CardId.DECAY), curse(CardId.DECAY)]).player.current_hp == 46

def hand_end(card):
    cs = make_state([card], enemy_count=1)
    card.on_turn_end_in_hand(CombatSimulator(cs))
    return cs

def hand_end(card, **status):
    cs = make_state([card], enemy_count=1)
    for sid, amount in status.items():
        cs.player.apply_status(StatusId[sid], amount)
    card.on_turn_end_in_hand(CombatSimulator(cs))
    return cs

def test_shame_and_doubt_apply_two_stacks_when_absent_else_one():
    assert hand_end(curse(CardId.SHAME)).player.status[StatusId.FRAIL].amount == 2
    assert hand_end(curse(CardId.DOUBT)).player.status[StatusId.WEAK].amount == 2
    assert hand_end(curse(CardId.SHAME), FRAIL=1).player.status[StatusId.FRAIL].amount == 2
    assert hand_end(curse(CardId.DOUBT), WEAK=3).player.status[StatusId.WEAK].amount == 4

def test_shame_leaves_one_frail_for_the_next_player_turn():
    assert end_turn([curse(CardId.SHAME)]).player.status[StatusId.FRAIL].amount == 1
    assert end_turn([curse(CardId.DOUBT)]).player.status[StatusId.WEAK].amount == 1

def test_shame_is_blocked_by_artifact():
    cs = make_state([curse(CardId.SHAME)], enemy_count=1)
    cs.player.apply_status(StatusId.ARTIFACT, 1)
    cs.player.hand[0].on_turn_end_in_hand(CombatSimulator(cs))
    assert StatusId.FRAIL not in cs.player.status and StatusId.ARTIFACT not in cs.player.status

def test_dead_curses_do_nothing_at_turn_end():
    for cid in (CardId.INJURY, CardId.WRITHE, CardId.GREED, CardId.CURSE_OF_THE_BELL, CardId.GUILTY, CardId.NORMALITY):
        assert end_turn([curse(cid)]).player.current_hp == 50

def test_curse_in_discard_does_nothing():
    cs = make_state([strike()], enemy_count=1)
    cs.player.discard_pile.append(curse(CardId.DECAY))
    CombatSimulator(cs).end_turn()
    assert cs.player.current_hp == 50


# ---- Ethereal / Retain
def test_ethereal_curses_exhaust_at_turn_end_after_taking_effect():
    cs = end_turn([curse(CardId.CLUMSY), curse(CardId.ASCENDERS_BANE), curse(CardId.FOLLY)])
    ids = {c.card_id for c in cs.player.exhaust_pile}
    assert {CardId.CLUMSY, CardId.ASCENDERS_BANE, CardId.FOLLY} <= ids
    assert not any(c.type == CardType.Curse for c in cs.player.discard_pile)

def test_poor_sleep_is_retained():
    cs = make_state([curse(CardId.POOR_SLEEP), strike()], enemy_count=1)
    sim = CombatSimulator(cs)
    sim.end_turn()
    assert any(c.card_id == CardId.POOR_SLEEP for c in cs.player.hand) or \
        any(c.card_id == CardId.POOR_SLEEP for c in cs.player.draw_pile + cs.player.discard_pile)
    assert not any(c.card_id == CardId.POOR_SLEEP for c in cs.player.discard_pile)

def test_a_regular_unplayable_curse_is_discarded():
    cs = end_turn([curse(CardId.INJURY)])
    assert any(c.card_id == CardId.INJURY for c in cs.player.discard_pile + cs.player.hand + cs.player.draw_pile)


# ---- Spore Mind
def test_spore_mind_costs_one_and_exhausts_when_played():
    c = curse(CardId.SPORE_MIND)
    assert c.energy_cost == 1 and not c.is_unplayable
    cs = make_state([c], enemy_count=1)
    sim = CombatSimulator(cs)
    sim.play_card(0, 0)
    assert cs.energy == 2
    assert [x.card_id for x in cs.player.exhaust_pile] == [CardId.SPORE_MIND]
    assert cs.player.hand == []


# ---- Normality
def test_normality_limits_a_turn_to_three_cards():
    cs = make_state([curse(CardId.NORMALITY)] + [strike() for _ in range(5)], enemy_count=1)
    cs.energy = cs.max_energy = 10
    sim = CombatSimulator(cs)
    for _ in range(3):
        sim.play_card(1, 0)
    assert not cs.player.hand[1].can_play_card(sim, 0)

def test_without_normality_there_is_no_limit():
    cs = make_state([strike() for _ in range(5)], enemy_count=1)
    cs.energy = cs.max_energy = 10
    sim = CombatSimulator(cs)
    for _ in range(4):
        sim.play_card(0, 0)
    assert cs.player.hand[0].can_play_card(sim, 0)

def test_normality_counts_cards_played_before_it_was_drawn():
    cs = make_state([curse(CardId.NORMALITY), strike()], enemy_count=1)
    cs.cards_played = 3
    assert not cs.player.hand[1].can_play_card(CombatSimulator(cs), 0)


def bridge_card(cid, can_play, cost=1, ctype="Attack", target="AnyEnemy", keywords=()):
    return {"id": cid, "type": ctype, "name": cid.title(), "can_play": can_play, "cost": str(cost), "is_upgraded": False,
            "target_type": target, "description": "", "card_keywords": list(keywords)}

def loaded_hand(*cards, energy=3):
    """Mirror of what load does after reading the hand: apply the Normality inference."""
    cs = make_state([Card.from_dict(c) for c in cards], enemy_count=1)
    cs.energy = energy
    cs._infer_normality_plays()
    return cs

NORMALITY = bridge_card("NORMALITY", False, 0, "Curse", "None", ["Unplayable"])

def test_normality_inferred_when_an_affordable_card_is_shown_unplayable():
    cs = loaded_hand(NORMALITY, bridge_card("STRIKE_IRONCLAD", False))
    assert cs.cards_played == 3
    assert not cs.player.hand[1].is_unplayable          # the sim now derives playability itself
    assert not cs.player.hand[1].can_play_card(CombatSimulator(cs), 0)

def test_normality_not_inferred_when_a_card_is_playable():
    cs = loaded_hand(NORMALITY, bridge_card("STRIKE_IRONCLAD", True))
    assert cs.cards_played == 0

def test_normality_not_inferred_when_the_card_is_just_too_expensive():
    cs = loaded_hand(NORMALITY, bridge_card("BLUDGEON", False, 3), energy=1)
    assert cs.cards_played == 0

def test_normality_not_inferred_for_a_dead_hand():
    cs = loaded_hand(NORMALITY, bridge_card("WOUND", False, 0, "Status", "None", ["Unplayable"]))
    assert cs.cards_played == 0

def test_no_inference_without_normality():
    cs = loaded_hand(bridge_card("STRIKE_IRONCLAD", False))
    assert cs.cards_played == 0

def test_bad_luck_loses_13_hp_that_block_cannot_stop():
    assert end_turn([curse(CardId.BAD_LUCK)]).player.current_hp == 50 - 13
    cs = make_state([curse(CardId.BAD_LUCK)], enemy_count=1)
    cs.player.block = 20
    CombatSimulator(cs).end_turn()
    assert cs.player.current_hp == 37

def test_bad_luck_is_eternal_and_unplayable_and_two_stack():
    c = curse(CardId.BAD_LUCK)
    assert c.type == CardType.Curse and c.unplayable and c.card_id in ETERNAL_CARDS
    assert end_turn([curse(CardId.BAD_LUCK), curse(CardId.BAD_LUCK)]).player.current_hp == 50 - 26

def test_debt_does_nothing_in_the_sim_but_cannot_be_played():
    c = curse(CardId.DEBT)
    assert c.unplayable and end_turn([c]).player.current_hp == 50

# ------------------------------------------------------------ cards the sim does not know
RAW = {"id": "FAKE_NEW_CARD", "name": "Fake New Card", "type": "Skill", "cost": "2", "can_play": True, "is_upgraded": True,
       "target_type": "None", "description": "Does something."}

def test_unknown_card_becomes_a_wound_that_keeps_its_name(capsys):
    c = Card.from_dict(RAW)
    assert c.card_id == CardId.NOT_IMPLEMENTED and c.name == "Fake New Card" and c.is_upgraded
    assert c.type == CardType.Status and c.unplayable and c.energy_cost == 0
    Card.from_dict(RAW)
    assert capsys.readouterr().out.count("not implemented") == 1       # said once

def test_unknown_card_does_nothing_at_turn_end_and_cannot_be_played():
    c = Card.from_dict(RAW)
    assert end_turn([c]).player.current_hp == 50
    with pytest.raises(Exception):
        CombatSimulator(make_state([Card.from_dict(RAW)], enemy_count=1)).play_card(0, 0)

def test_unknown_offered_card_keeps_its_place_on_the_screen():
    cs = make_state([Card.create(CardId.DECAY)], enemy_count=1)
    from sts2_lite.combat import PendingChoice
    cs.pending_choice = PendingChoice("discover", [0, 1, 2], "offer", hidden=True, offers=[])
    cs.adopt_offer([{"id": "HEADBUTT", "is_upgraded": False}, {"id": "FAKE_NEW_CARD", "name": "Fake", "is_upgraded": False}])
    assert [c.card_id for c in cs.pending_choice.offers] == [CardId.HEADBUTT, CardId.NOT_IMPLEMENTED] and cs.pending_choice.indices == [0, 1]

import pytest

@pytest.mark.parametrize("card_id,name", [("SPOILS_MAP", "Spoils Map"), ("LANTERN_KEY", "Lantern Key"), ("BYRDONIS_EGG", "Byrdonis Egg"), ("DOWSING", "Dowsing")])
def test_a_quest_card_loads_as_itself_and_is_dead_like_a_wound(capsys, card_id, name):
    c = Card.from_dict(dict(RAW, id=card_id, name=name, type="Quest", cost=-1, can_play=False, is_upgraded=False))
    assert c.card_id == CardId[card_id] and c.name == name and c.type == CardType.Quest
    assert c.unplayable and c.is_unplayable and c.energy_cost == 0 and not c.is_upgradable
    assert "not implemented" not in capsys.readouterr().out

def test_a_quest_card_in_hand_is_never_playable_and_stays_put_at_end_of_turn():
    from sts2_lite.combat import CombatSimulator
    quest = Card.create_quest(CardId.SPOILS_MAP)
    cs = make_state([quest], enemy_count=1)
    sim = CombatSimulator(cs)
    assert all(a["action"] != "play_card" for a in sim.get_available_actions())
    sim.end_turn()
    assert any(c.card_id == CardId.SPOILS_MAP for c in cs.player.discard_pile + cs.player.draw_pile + cs.player.hand)
    assert not cs.player.exhaust_pile

def test_quest_cards_cannot_be_transformed():
    from sts2_lite.card.tables import transform_options
    assert transform_options(Card.create_quest(CardId.LANTERN_KEY)) == []


# ------------------------------------------------------------ Enthralled
def test_enthralled_costs_two_and_is_eternal():
    c = curse(CardId.ENTHRALLED)
    assert c.type == CardType.Curse and not c.unplayable and c.energy_cost == 2 and CardKeyword.ETERNAL in c.keywords and not c.is_upgradable

def test_enthralled_blocks_every_other_card_while_in_hand():
    cs = make_state([curse(CardId.ENTHRALLED), strike(), defend()], enemy_count=1)
    sim = CombatSimulator(cs)
    assert not cs.player.hand[1].can_play_card(sim, 0) and not cs.player.hand[2].can_play_card(sim, 0)
    assert [a["card_index"] for a in sim.get_available_actions() if a["action"] == "play_card"] == [0]

def test_playing_enthralled_frees_the_hand():
    cs = make_state([curse(CardId.ENTHRALLED), strike()], enemy_count=1)
    sim = CombatSimulator(cs)
    sim.play_card(0, 0)
    assert cs.energy == 1 and cs.player.discard_pile[-1].card_id == CardId.ENTHRALLED
    assert cs.player.hand[0].can_play_card(sim, 0)

def test_enthralled_cannot_be_played_without_two_energy():
    cs = make_state([curse(CardId.ENTHRALLED), strike()], enemy_count=1)
    cs.energy = 1
    sim = CombatSimulator(cs)
    assert not any(a["action"] == "play_card" for a in sim.get_available_actions())

def test_two_enthralled_can_both_be_played():
    cs = make_state([curse(CardId.ENTHRALLED), curse(CardId.ENTHRALLED), strike()], enemy_count=1)
    cs.energy = 4
    sim = CombatSimulator(cs)
    assert cs.player.hand[1].can_play_card(sim, 0) and not cs.player.hand[2].can_play_card(sim, 0)
