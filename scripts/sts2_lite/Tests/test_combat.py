from __future__ import annotations
import pytest
import itertools
from sts2_lite.card import Card, CardId, CardType, TargetType
from sts2_lite.combat import CombatSimulator, CombatState
from sts2_lite.enemy import Enemy
from sts2_lite.player import Player
from sts2_lite.status import StatusId
from sts2_lite import card as card_module
from decimal import Decimal
from sts2_lite.creature import Creature
from sts2_lite.damage import modify_damage
from sts2_lite.relic import RelicId
from sts2_lite.Tests.card import test_card as card_tests
from sts2_lite.Tests.relic import test_always_on as relic_tests
from sts2_lite.Tests.relic.test_always_on import held, relic
from data_paths import RELICS


# ---------------------------------------------------------------- helpers
def make_card(card_id, name, card_type, cost, target):
    c = Card()
    c.card_id, c.name, c.type = card_id, name, card_type
    c.energy_cost, c.target_type = cost, target
    c.is_upgraded = False
    c.is_unplayable = False
    return c

def strike():
    return make_card(CardId.STRIKE_IRONCLAD, "Strike", CardType.Attack, 1, TargetType.AnyEnemy)

def inflame():
    return make_card(CardId.INFLAME, "Inflame", CardType.Power, 1, TargetType.Self)

def crimson_mantle():
    return make_card(CardId.CRIMSON_MANTLE, "Crimson Mantle", CardType.Power, 1, TargetType.Self)

def make_state(hand=None, draw=None, discard=None, energy=3):
    p = Player()
    p.max_hp = p.current_hp = 50
    p.hand = list(hand or [])
    p.draw_pile = list(draw or [])
    p.discard_pile = list(discard or [])
    e = Enemy()
    e.max_hp = e.current_hp = 40
    e.enemy_id = "TEST_ENEMY"
    e.attack_damage, e.num_attacks = 0, 1
    cs = CombatState()
    cs.player, cs.enemies = p, [e]
    cs.energy = cs.max_energy = energy
    cs.turn_number = 1
    return cs

def all_cards(player):
    return player.hand + player.draw_pile + player.discard_pile


# ---------------------------------------------------------------- power cards
@pytest.mark.parametrize("make_power", [inflame, crimson_mantle])
def test_power_card_leaves_the_hand(make_power):
    cs = make_state(hand=[make_power()])
    CombatSimulator(cs).play_card(0, 0)
    assert cs.player.hand == []

@pytest.mark.parametrize("make_power", [inflame, crimson_mantle])
def test_power_card_is_in_no_pile_after_play(make_power):
    power = make_power()
    cs = make_state(hand=[power], draw=[strike()], discard=[strike()])
    CombatSimulator(cs).play_card(0, 0)
    assert power not in all_cards(cs.player)

def test_power_card_still_has_its_effect():
    cs = make_state(hand=[inflame()])
    CombatSimulator(cs).play_card(0, 0)
    assert cs.player.status_amount(StatusId.STRENGTH) == 2

def test_power_card_reduces_total_card_count_by_one():
    cs = make_state(hand=[inflame(), strike()], draw=[strike()], discard=[strike()])
    CombatSimulator(cs).play_card(0, 0)
    assert len(all_cards(cs.player)) == 3

def test_power_card_is_not_reshuffled_into_the_draw_pile():
    power = inflame()
    cs = make_state(hand=[power], discard=[strike(), strike()])
    CombatSimulator(cs).play_card(0, 0)
    cs.player.shuffle_discard_into_draw()
    assert power not in cs.player.draw_pile
    assert len(cs.player.draw_pile) == 2

def test_power_card_costs_energy():
    cs = make_state(hand=[inflame()])
    CombatSimulator(cs).play_card(0, 0)
    assert cs.energy == 2


# ---------------------------------------------------------------- other card types
def test_attack_card_goes_to_discard_pile():
    played = strike()
    cs = make_state(hand=[played])
    CombatSimulator(cs).play_card(0, 0)
    assert cs.player.hand == []
    assert cs.player.discard_pile == [played]


# ---------------------------------------------------------------- cards with no target
def bridge_card(card_id="SLIMED", name="Slimed", card_type="Status", cost="1", target_type="None"):
    return {"id": card_id, "name": name, "type": card_type, "cost": cost, "target_type": target_type,
            "can_play": True, "is_upgraded": False}

def test_bridge_none_target_becomes_the_none_enum():
    assert Card.from_dict(bridge_card()).target_type == TargetType.NONE

def test_card_with_no_target_is_offered_as_an_action():
    slimed = make_card(CardId.SLIMED, "Slimed", CardType.Status, 1, TargetType.NONE)
    actions = CombatSimulator(make_state([slimed])).get_available_actions()
    assert {"action": "play_card", "card_index": 0, "target": 0} in actions

def test_bridge_slimed_is_offered_as_an_action():
    cs = make_state([Card.from_dict(bridge_card())])
    actions = CombatSimulator(cs).get_available_actions()
    assert any(a["action"] == "play_card" for a in actions)

def test_card_with_no_target_is_not_offered_without_energy():
    slimed = make_card(CardId.SLIMED, "Slimed", CardType.Status, 1, TargetType.NONE)
    actions = CombatSimulator(make_state([slimed], energy=0)).get_available_actions()
    assert [a["action"] for a in actions] == ["end_turn"]

def test_card_with_no_target_is_offered_once():
    slimed = make_card(CardId.SLIMED, "Slimed", CardType.Status, 1, TargetType.NONE)
    cs = make_state([slimed, strike()])
    actions = CombatSimulator(cs).get_available_actions()
    plays = [a for a in actions if a["action"] == "play_card" and a["card_index"] == 0]
    assert len(plays) == 1

def test_card_with_no_target_can_be_played_through_perform_action():
    slimed = make_card(CardId.SLIMED, "Slimed", CardType.Status, 1, TargetType.NONE)
    drawn = strike()
    cs = make_state([slimed], draw=[drawn])
    sim = CombatSimulator(cs)
    action = next(a for a in sim.get_available_actions() if a["action"] == "play_card")
    sim.perform_action(action)
    assert cs.player.hand == [drawn]
    assert cs.energy == 2
    assert slimed not in cs.player.discard_pile


# ---------------------------------------------------------------- the played card leaves the hand first

def pommel_strike(upgraded=False):
    c = make_card(CardId.POMMEL_STRIKE, "Pommel Strike", CardType.Attack, 1, TargetType.AnyEnemy)
    c.is_upgraded = upgraded
    return c

def slimed():
    return make_card(CardId.SLIMED, "Slimed", CardType.Status, 1, TargetType.NONE)

def defend():
    return make_card(CardId.DEFEND_IRONCLAD, "Defend", CardType.Skill, 1, TargetType.Self)

def full_hand_with(card, others=9):
    return [card] + [defend() for _ in range(others)]

def test_pommel_strike_draws_from_a_full_hand():
    pommel, drawn = pommel_strike(), strike()
    cs = make_state(full_hand_with(pommel), draw=[drawn])
    CombatSimulator(cs).play_card(0, 0)
    assert drawn in cs.player.hand
    assert len(cs.player.hand) == 10
    assert cs.enemies[0].current_hp == 40 - 9

def test_upgraded_pommel_strike_draws_two_with_room_for_both():
    pommel = pommel_strike(upgraded=True)
    a, b = strike(), strike()
    cs = make_state(full_hand_with(pommel, others=8), draw=[a, b])
    CombatSimulator(cs).play_card(0, 0)
    assert a in cs.player.hand and b in cs.player.hand
    assert len(cs.player.hand) == 10

def test_slimed_draws_from_a_full_hand():
    drawn = strike()
    cs = make_state(full_hand_with(slimed()), draw=[drawn])
    CombatSimulator(cs).play_card(0, 0)
    assert drawn in cs.player.hand
    assert len(cs.player.hand) == 10

def test_a_full_hand_still_caps_draws_beyond_the_freed_slot():
    pommel = pommel_strike(upgraded=True)
    a, b = strike(), strike()
    cs = make_state(full_hand_with(pommel), draw=[a, b])
    CombatSimulator(cs).play_card(0, 0)
    assert len(cs.player.hand) == 10
    assert len(cs.player.draw_pile) == 1

def test_played_card_is_not_in_the_hand_during_its_effect(monkeypatch):
    seen = {}
    cs = make_state([defend(), strike()])
    played = cs.player.hand[1]
    def probe(card, combat, target_index, is_upgraded=False):
        seen["in_hand"] = card in combat.combat_state.player.hand
        seen["hand_size"] = len(combat.combat_state.player.hand)
    monkeypatch.setitem(card_module.GET_CARD_FUNCTION, CardId.STRIKE_IRONCLAD, probe)
    CombatSimulator(cs).play_card(1, 0)
    assert seen == {"in_hand": False, "hand_size": 1}

def test_other_cards_keep_their_order_in_the_hand():
    a, b, c, d = strike(), defend(), strike(), defend()
    cs = make_state([a, b, c, d])
    CombatSimulator(cs).play_card(2, 0)
    assert cs.player.hand == [a, b, d]

def test_an_illegal_target_puts_the_card_back_where_it_was():
    a, b, c = defend(), strike(), defend()
    cs = make_state([a, b, c])
    with pytest.raises(ValueError):
        CombatSimulator(cs).play_card(1, 7)
    assert cs.player.hand == [a, b, c]
    assert cs.player.discard_pile == []
    assert cs.energy == 3

def test_an_unplayable_card_stays_in_the_hand():
    a = strike()
    cs = make_state([a], energy=0)
    with pytest.raises(ValueError):
        CombatSimulator(cs).play_card(0, 0)
    assert cs.player.hand == [a]


# ---- where the played card ends up
def test_a_played_attack_goes_to_the_discard_pile():
    s = strike()
    cs = make_state([s])
    CombatSimulator(cs).play_card(0, 0)
    assert cs.player.discard_pile == [s]
    assert cs.player.exhaust_pile == []

def test_an_exhausting_card_goes_to_the_exhaust_pile_not_the_discard():
    s = slimed()
    cs = make_state([s], draw=[strike()])
    CombatSimulator(cs).play_card(0, 0)
    assert cs.player.exhaust_pile == [s]
    assert cs.player.discard_pile == []
    assert s not in cs.player.hand

def test_a_power_goes_to_no_pile():
    p = inflame()
    cs = make_state([p])
    CombatSimulator(cs).play_card(0, 0)
    assert p not in all_cards(cs.player)
    assert cs.player.exhaust_pile == []

def test_exhaust_card_removes_it_from_whichever_pile_holds_it():
    for pile in ("hand", "draw_pile", "discard_pile"):
        cs = make_state()
        c = strike()
        getattr(cs.player, pile).append(c)
        cs.player.exhaust_card(c)
        assert c not in getattr(cs.player, pile)
        assert cs.player.exhaust_pile == [c]

def test_exhaust_pile_is_read_from_the_bridge():
    state = {"max_hp": 80, "hp": 80, "block": 0, "status": [], "hand": [], "draw_pile": [],
             "discard_pile": [], "exhaust_pile": [bridge_card()]}
    assert [c.card_id for c in Player.from_dict(state).exhaust_pile] == [CardId.SLIMED]

def test_missing_exhaust_pile_from_the_bridge_means_empty():
    state = {"max_hp": 80, "hp": 80, "block": 0, "status": [], "hand": [], "draw_pile": [], "discard_pile": []}
    assert Player.from_dict(state).exhaust_pile == []

def test_exhaust_pile_is_copied_separately():
    cs = make_state()
    cs.player.exhaust_pile.append(strike())
    clone = CombatState.deepcopy(cs)
    clone.player.exhaust_pile.append(strike())
    assert len(cs.player.exhaust_pile) == 1 and len(clone.player.exhaust_pile) == 2


# ---------------------------------------------------------------- resolve order
def test_card_played_fires_before_the_card_reaches_its_pile():
    import sts2_lite.combat as combat_module
    cs = make_state([strike()])
    c = cs.player.hand[0]
    seen = {}
    sim = CombatSimulator(cs)
    real = sim.fire
    def fire(event, *args):
        if event.name == "CARD_PLAYED":
            seen["in_pile"] = c in cs.player.discard_pile
            seen["in_hand"] = c in cs.player.hand
        return real(event, *args)
    sim.fire = fire
    sim.play_card(0, 0)
    assert seen == {"in_pile": False, "in_hand": False}
    assert c in cs.player.discard_pile

def test_exhaust_event_fires_after_card_played():
    cs = make_state([slimed()])
    sim = CombatSimulator(cs)
    events = []
    real = sim.fire
    sim.fire = lambda event, *a: (events.append(event.name), real(event, *a))[1]
    sim.play_card(0, 0)
    assert events.index("CARD_PLAYED") < events.index("CARD_EXHAUSTED")

def test_non_exhausting_card_fires_no_exhaust_event():
    cs = make_state([strike()])
    sim = CombatSimulator(cs)
    events = []
    real = sim.fire
    sim.fire = lambda event, *a: (events.append(event.name), real(event, *a))[1]
    sim.play_card(0, 0)
    assert "CARD_EXHAUSTED" not in events

def test_illegal_target_restores_the_card_at_its_index():
    cs = make_state([defend(), strike(), defend()])
    c = cs.player.hand[1]
    with pytest.raises(Exception):
        CombatSimulator(cs).play_card(1, 5)
    assert cs.player.hand[1] is c and len(cs.player.hand) == 3
    assert c not in cs.player.discard_pile

def test_tremble_is_exhausted_after_play():
    t = make_card(CardId.TREMBLE, "Tremble", CardType.Skill, 1, TargetType.AnyEnemy)
    cs = make_state([t])
    CombatSimulator(cs).play_card(0, 0)
    assert cs.player.exhaust_pile == [t] and cs.player.discard_pile == []
    assert cs.enemies[0].status[StatusId.VULNERABLE].amount > 0


def card(card_id, cost=1, kind=CardType.Skill, target=TargetType.Self, upgraded=False):
    return card_tests.make_card(card_id, card_id.name.title(), kind, cost, target, upgraded)

def thrash():
    return card(CardId.THRASH, 1, CardType.Attack, TargetType.AnyEnemy)

def with_draw_pile(cs, n=10):
    cs.player.draw_pile = [relic_tests.defend() for _ in range(n)]
    return cs


# ---------------------------------------------------------------- damage rounding (Hook.ModifyDamage, decimal)
@pytest.mark.parametrize("weak, vulnerable, shrink", list(itertools.product([False, True], [False, True], [False, True])))
def test_damage_matches_decimal_arithmetic(weak, vulnerable, shrink):
    for base, slow in itertools.product(range(60), range(0, 110, 10)):
        attacker, target = Creature(), Creature()
        expected = Decimal(base)
        if weak:
            attacker.apply_status(StatusId.WEAK, 1); expected *= Decimal("0.75")
        if vulnerable:
            target.apply_status(StatusId.VULNERABLE, 1); expected *= Decimal("1.5")
        if shrink:
            attacker.apply_status(StatusId.SHRINK, 1); expected *= Decimal("0.7")
        if slow:
            target.apply_status(StatusId.SLOW, slow); expected *= 1 + Decimal(slow) / 100
        assert modify_damage(base, attacker, target) == int(expected), (base, slow)

def test_damage_that_floats_used_to_round_down():
    attacker, target = Creature(), Creature()
    target.apply_status(StatusId.VULNERABLE, 1)
    target.apply_status(StatusId.SLOW, 40)
    assert modify_damage(30, attacker, target) == 63        # was 62


# ---------------------------------------------------------------- Unceasing Top (CombatManager.CheckForEmptyHand)
def test_unceasing_top_waits_for_pommel_strike_to_draw():
    cs = held(with_draw_pile(card_tests.make_state([pommel_strike()], enemy_count=1, enemy_hp=100)), RelicId.UNCEASING_TOP)
    CombatSimulator(cs).play_card(0, 0)
    assert len(cs.player.hand) == 1

def test_unceasing_top_draws_when_second_wind_empties_the_hand():
    cs = held(with_draw_pile(card_tests.make_state([card(CardId.SECOND_WIND), relic_tests.defend(), relic_tests.defend()], enemy_count=1)), RelicId.UNCEASING_TOP)
    CombatSimulator(cs).play_card(0, 0)
    assert len(cs.player.hand) == 1 and len(cs.player.exhaust_pile) == 2

def test_unceasing_top_draws_when_fiend_fire_empties_the_hand():
    fiend_fire = card(CardId.FIEND_FIRE, 2, CardType.Attack, TargetType.AnyEnemy)
    cs = held(with_draw_pile(card_tests.make_state([fiend_fire, relic_tests.defend()], enemy_count=1, enemy_hp=100)), RelicId.UNCEASING_TOP)
    CombatSimulator(cs).play_card(0, 0)
    assert len(cs.player.hand) == 1

def test_unceasing_top_waits_for_a_choice_to_finish_the_play():
    headbutt = card(CardId.HEADBUTT, 1, CardType.Attack, TargetType.AnyEnemy)
    cs = held(with_draw_pile(card_tests.make_state([headbutt], enemy_count=1, enemy_hp=100)), RelicId.UNCEASING_TOP)
    cs.player.discard_pile = [relic_tests.strike(), card(CardId.BASH, 2, CardType.Attack, TargetType.AnyEnemy)]
    sim = CombatSimulator(cs)
    sim.play_card(0, 0)
    assert cs.player.hand == [] and cs.pending_choice is not None
    sim.choose_card(1)
    assert [c.card_id for c in cs.player.hand] == [CardId.BASH]

def test_unceasing_top_does_not_draw_while_the_hand_has_cards():
    cs = held(with_draw_pile(card_tests.make_state([relic_tests.defend(), relic_tests.defend()], enemy_count=1)), RelicId.UNCEASING_TOP)
    CombatSimulator(cs).play_card(0, 0)
    assert len(cs.player.hand) == 1


# ---------------------------------------------------------------- Havoc (CardCmd.AutoPlay)
def test_havoc_plays_slimed_instead_of_exhausting_it_unplayed():
    cs = with_draw_pile(card_tests.make_state([card(CardId.HAVOC)], enemy_count=1))
    cs.player.draw_pile.append(Card.create_slimed())
    CombatSimulator(cs).play_card(0, 0)
    assert len(cs.player.hand) == 1
    assert [c.card_id for c in cs.player.exhaust_pile] == [CardId.SLIMED]

def test_havoc_still_exhausts_an_unplayable_card_unplayed():
    cs = with_draw_pile(card_tests.make_state([card(CardId.HAVOC)], enemy_count=1))
    cs.player.draw_pile.append(Card.create_wound())
    CombatSimulator(cs).play_card(0, 0)
    assert cs.player.hand == [] and [c.card_id for c in cs.player.exhaust_pile] == [CardId.WOUND]


# ---------------------------------------------------------------- Crimson Mantle (CrimsonMantlePower.IncrementSelfDamage)
def test_crimson_mantle_loses_one_hp_per_copy_played():
    mantle = lambda: card(CardId.CRIMSON_MANTLE, 1, CardType.Power)
    cs = with_draw_pile(card_tests.make_state([mantle(), mantle()], enemy_count=1, enemy_hp=100))
    sim = CombatSimulator(cs)
    sim.play_card(0, 0)
    sim.play_card(0, 0)
    sim.end_turn()
    assert cs.player.current_hp == 50 - 2 and cs.player.block == 14

def test_crimson_mantle_plays_survive_a_copy():
    from sts2_lite.combat import CombatState
    cs = card_tests.make_state([card(CardId.CRIMSON_MANTLE, 1, CardType.Power)], enemy_count=1)
    CombatSimulator(cs).play_card(0, 0)
    assert CombatState.deepcopy(cs).player.crimson_mantle_plays == 1

def test_crimson_mantle_plays_are_carried_to_a_loaded_state():
    from sts2_lite.combat import CombatState
    old = card_tests.make_state([], enemy_count=1)
    old.player.apply_status(StatusId.CRIMSON_MANTLE, 18)
    old.player.crimson_mantle_plays = 2
    new = CombatState.deepcopy(old)
    new.player.crimson_mantle_plays = 1
    new.carry_combat_counters(old)
    assert new.player.crimson_mantle_plays == 2


# ---------------------------------------------------------------- Unmovable (UnmovablePower)
def test_unmovable_doubles_every_block_second_wind_gives():
    cs = card_tests.make_state([card(CardId.SECOND_WIND), relic_tests.defend(), relic_tests.defend()], enemy_count=1)
    cs.player.apply_status(StatusId.UNMOVABLE, 1)
    CombatSimulator(cs).play_card(0, 0)
    assert cs.player.block == 2 * (5 * 2)

def test_unmovable_tells_two_plays_of_the_same_card_object_apart():
    shared = relic_tests.defend()
    cs = card_tests.make_state([shared], enemy_count=1)
    cs.player.apply_status(StatusId.UNMOVABLE, 1)
    sim = CombatSimulator(cs)
    sim.play_card(0, 0)
    cs.player.hand.append(cs.player.discard_pile.pop())
    sim.play_card(0, 0)
    assert cs.player.block == 10 + 5


# ---------------------------------------------------------------- Thrash (Thrash.OnPlay)
def thrash_state(*relic_ids):
    cs = card_tests.make_state([thrash(), relic_tests.strike()], enemy_count=1, enemy_hp=200)
    return held(cs, *relic_ids)

def thrash_bonus(cs):
    return next(c for c in cs.player.discard_pile if c.card_id == CardId.THRASH).bonus_damage

def test_thrash_counts_strike_dummy_on_the_strike_it_exhausts():
    cs = thrash_state(RelicId.STRIKE_DUMMY)
    CombatSimulator(cs).play_card(0, 0)
    assert thrash_bonus(cs) == 6 + 3

def test_thrash_counts_miniature_cannon_by_the_exhausted_card_not_thrash():
    cs = card_tests.make_state([thrash().upgraded_copy(), relic_tests.strike()], enemy_count=1, enemy_hp=200)
    held(cs, RelicId.MINIATURE_CANNON)
    CombatSimulator(cs).play_card(0, 0)
    assert thrash_bonus(cs) == 6

def test_thrash_doubled_by_pen_nib_does_not_double_its_bonus():
    cs = thrash_state(RelicId.PEN_NIB)
    relic(cs, RelicId.PEN_NIB).counter = 9
    CombatSimulator(cs).play_card(0, 0)
    assert cs.enemies[0].current_hp == 200 - 2 * 8 and thrash_bonus(cs) == 6

def test_thrash_as_the_ninth_attack_reads_the_next_attacks_pen_nib():
    cs = thrash_state(RelicId.PEN_NIB)
    relic(cs, RelicId.PEN_NIB).counter = 8
    CombatSimulator(cs).play_card(0, 0)
    assert thrash_bonus(cs) == 12


def test_crimson_mantle_block_is_given_once():
    cs = with_draw_pile(card_tests.make_state([card(CardId.CRIMSON_MANTLE, 1, CardType.Power)], enemy_count=1, enemy_hp=100))
    sim = CombatSimulator(cs)
    sim.play_card(0, 0)
    sim.end_turn()
    assert cs.player.block == 7 and cs.player.current_hp == 49

def test_crimson_mantle_block_still_sets_off_juggernaut():
    cs = with_draw_pile(card_tests.make_state([card(CardId.CRIMSON_MANTLE, 1, CardType.Power)], enemy_count=1, enemy_hp=100))
    cs.player.apply_status(StatusId.JUGGERNAUT, 5)
    sim = CombatSimulator(cs)
    sim.play_card(0, 0)
    sim.end_turn()
    assert cs.enemies[0].current_hp == 100 - 5


# ---------------------------------------------------------------- turn 2/3 relics (AfterBlockCleared, before the draw)
def test_sparkling_rouge_strength_is_up_before_hellraiser_plays_drawn_strikes():
    cs = card_tests.make_state([], enemy_count=1, enemy_hp=200)
    held(cs, RelicId.SPARKLING_ROUGE)
    cs.turn_number = 2
    cs.player.draw_pile = [relic_tests.strike() for _ in range(5)]
    cs.player.apply_status(StatusId.HELLRAISER, 1)
    CombatSimulator(cs).end_turn()
    assert cs.enemies[0].current_hp == 200 - 5 * 7

def test_horn_cleat_block_is_there_during_the_draw():
    cs = with_draw_pile(card_tests.make_state([], enemy_count=1))
    held(cs, RelicId.HORN_CLEAT)
    sim = CombatSimulator(cs)
    seen = []
    cs.player.draw_hook = lambda c, *_: seen.append(cs.player.block)
    sim.end_turn()
    assert seen[0] == 14 and cs.player.block == 14


# ---------------------------------------------------------------- Mummified Hand (MummifiedHand.AfterCardPlayed)
@pytest.mark.parametrize("seed", range(20))
def test_mummified_hand_skips_skills_corruption_already_made_free(seed):
    from sts2_lite import rng
    rng.seed(seed)
    cs = card_tests.make_state([inflame(), relic_tests.defend(), relic_tests.defend(), relic_tests.defend(), relic_tests.strike()], enemy_count=1)
    held(cs, RelicId.MUMMIFIED_HAND)
    cs.player.apply_status(StatusId.CORRUPTION, 1)
    CombatSimulator(cs).play_card(0, 0)
    assert cs.player.hand[-1].energy_cost == 0
    assert all(c.restore_cost is None for c in cs.player.hand[:-1])

def test_mummified_hand_keeps_the_original_cost_of_a_card_already_cheaper():
    cs = card_tests.make_state([inflame(), card(CardId.STOMP, 3, CardType.Attack, TargetType.AllEnemies)], enemy_count=1)
    held(cs, RelicId.MUMMIFIED_HAND)
    cs.player.hand[1] = cs.player.hand[1].cheaper_this_turn(1)
    CombatSimulator(cs).play_card(0, 0)
    assert cs.player.hand[0].energy_cost == 0 and cs.player.hand[0].restore_cost == 3


# ---------------------------------------------------------------- dead targets (Creature.CanReceivePowers)
def bash():
    return card(CardId.BASH, 2, CardType.Attack, TargetType.AnyEnemy)

def test_lamp_from_capture_is_unspent_after_bash_killed_its_target():
    from sts2_lite.Tests.relic.test_always_on import relic as relic_of
    from sts2_lite.combat import CombatState
    import json
    from pathlib import Path
    raw = json.loads((RELICS / "unsettling_lamp_after_kill.json").read_text())
    cs = CombatState.from_dict(raw)
    assert not relic_of(cs, RelicId.UNSETTLING_LAMP).used

def test_bash_killing_its_target_does_not_spend_the_lamp():
    cs = held(card_tests.make_state([bash(), bash()], enemy_count=2, enemy_hp=5), RelicId.UNSETTLING_LAMP)
    cs.energy = 4
    cs.enemies[1].current_hp = cs.enemies[1].max_hp = 100
    sim = CombatSimulator(cs)
    sim.play_card(0, 0)
    assert not relic(cs, RelicId.UNSETTLING_LAMP).used
    sim.play_card(0, 0)
    assert cs.enemies[0].status_amount(StatusId.VULNERABLE) == 4      # second Bash is doubled

def test_vicious_draws_nothing_for_a_dead_target():
    cs = with_draw_pile(card_tests.make_state([bash()], enemy_count=2, enemy_hp=5))
    cs.player.apply_status(StatusId.VICIOUS, 1)
    CombatSimulator(cs).play_card(0, 0)
    assert cs.player.hand == []


def test_a_draw_waits_for_the_card_choice_of_a_card_it_played_itself():
    """Hellraiser plays a drawn Seeker Strike, which asks for a pick from the draw pile: the draws still to make wait for the answer
    (they used to go on, so the pick pointed past the end of a smaller pile)."""
    from sts2_lite.card import CardId, CardType, TargetType
    from sts2_lite.status import StatusId
    from sts2_lite.Tests.card.test_card import make_card, make_state
    seeker = make_card(CardId.SEEKER_STRIKE, "Seeker Strike", CardType.Attack, 1, TargetType.AnyEnemy)
    cs = make_state([], enemy_count=1, enemy_hp=500)
    cs.player.draw_pile = [make_card(CardId.DEFEND_IRONCLAD, "Defend", CardType.Skill, i, TargetType.Self) for i in range(10)] + [seeker]          # different costs, so the pick is a real choice; the end of the list is the top
    cs.player.apply_status(StatusId.HELLRAISER, 1)
    sim = CombatSimulator(cs)
    cs.player.draw_cards(4)
    assert cs.pending_choice is not None and len(cs.player.hand) == 0 and len(cs.player.draw_pile) == 10
    assert all(i < len(cs.player.draw_pile) for i in cs.pending_choice.indices)
    sim.perform_action([a for a in sim.get_available_actions() if a["action"] == "choose_card"][0])
    assert cs.pending_choice is None and len(cs.player.hand) == 4           # the picked card and the three draws that had waited


def test_the_turn_start_effects_wait_for_a_card_choice_the_hand_draw_asked_for():
    """The fifth card of the hand is a Seeker Strike that Hellraiser plays. Pendulum's draw (a turn-start effect) must not shrink the pile under its pick."""
    from sts2_lite.card import CardId, CardType, TargetType
    from sts2_lite.relic import RelicId, RelicInstance
    from sts2_lite.status import StatusId
    from sts2_lite.Tests.card.test_card import make_card, make_state
    defend = lambda cost: make_card(CardId.DEFEND_IRONCLAD, "Defend", CardType.Skill, cost, TargetType.Self)
    seeker = make_card(CardId.SEEKER_STRIKE, "Seeker Strike", CardType.Attack, 1, TargetType.AnyEnemy)
    cs = make_state([], enemy_count=1, enemy_hp=500)
    cs.player.draw_pile = [defend(i % 4) for i in range(7)] + [seeker] + [defend(0) for _ in range(4)]           # the end of the list is the top: four Defends, then the Seeker Strike
    cs.player.relics[RelicId.PENDULUM] = RelicInstance(RelicId.PENDULUM, counter=2)          # draws a card at this turn's start
    cs.player.apply_status(StatusId.HELLRAISER, 1)
    sim = CombatSimulator(cs)
    sim._start_player_turn(False)
    pending = cs.pending_choice
    assert pending is not None and all(i < len(cs.player.draw_pile) for i in pending.indices)
    size = len(cs.player.hand)
    sim.perform_action([a for a in sim.get_available_actions() if a["action"] == "choose_card"][0])
    assert cs.pending_choice is None and len(cs.player.hand) == size + 2          # the picked card and Pendulum's draw, which had waited


def test_radiance_is_the_games_name_for_radiant_tincture():
    """The game sends the potion's status as RADIANCE_POWER: read on the player, it is the sim's RADIANT_TINCTURE and gives its energy."""
    from sts2_lite.status import StatusInstance, status_id_of
    assert status_id_of("RADIANCE_POWER") == StatusId.RADIANT_TINCTURE and status_id_of("SKITTISH_POWER") == StatusId.SKITTISH
    instance = StatusInstance.from_dict({"id": "RADIANCE_POWER", "amount": 2})
    assert instance.status_id == StatusId.RADIANT_TINCTURE and instance.amount == 2
    cs = CombatState()
    cs.player = Player()
    cs.player.max_hp = cs.player.current_hp = 50
    cs.player.status[StatusId.RADIANT_TINCTURE] = instance
    cs.enemies = [Enemy()]
    cs.energy = cs.max_energy = 3
    sim = CombatSimulator(cs)
    sim._start_player_turn(False)
    assert cs.energy == 4 and cs.player.status[StatusId.RADIANT_TINCTURE].amount == 1


def test_an_enemy_that_shows_skittish_block_has_been_hit_this_turn():
    """The capture does not say whether Skittish has paid out this turn; the block it shows on the player's turn is the answer."""
    def gardener(block):
        return Enemy.from_dict({"entity_id": "PHANTASMAL_GARDENER_0", "max_hp": 28, "hp": 21, "block": block, "intents": [],
                                "status": [{"id": "SKITTISH_POWER", "name": "Skittish", "amount": 6}]})
    fresh, hit = gardener(0), gardener(6)
    assert not fresh.has_been_attacked_this_turn and hit.has_been_attacked_this_turn
    player = Player()
    hit.apply_attack_damage(10, player)
    assert hit.block == 0          # the 6 block took the first of the damage and Skittish did not pay out again
    fresh.apply_attack_damage(3, player)
    assert fresh.block == 6


def test_pen_nib_flashes_its_full_count_after_the_tenth_attack():
    from sts2_lite.relic import RelicId, RelicInstance
    assert RelicInstance.from_dict({"id": "PEN_NIB", "counter": 10}).counter == 0
    assert RelicInstance.from_dict({"id": "PEN_NIB", "counter": 9}).counter == 9


def test_losing_max_hp_at_full_hp_is_hp_lost_for_centennial_puzzle():
    """Brightest Flame at full HP: the game drew Centennial Puzzle's 3 cards."""
    from sts2_lite.card.ids import CardId, CardType, TargetType
    from sts2_lite.relic import RelicId, RelicInstance
    from sts2_lite.Tests.card.test_card import make_card, make_state
    flame = make_card(CardId.BRIGHTEST_FLAME, "Brightest Flame", CardType.Skill, 0, TargetType.Self)
    cs = make_state([flame], enemy_count=1)
    cs.player.draw_pile = [make_card(CardId.DEFEND_IRONCLAD, "Defend", CardType.Skill, i % 3, TargetType.Self) for i in range(10)]
    cs.player.relics[RelicId.CENTENNIAL_PUZZLE] = RelicInstance(RelicId.CENTENNIAL_PUZZLE)
    CombatSimulator(cs).play_card(0, 0)
    assert cs.player.max_hp == 48 and len(cs.player.hand) == 2 + 3 and cs.player.relics[RelicId.CENTENNIAL_PUZZLE].used
