"""The outcome score: _enemy_progress_left and what _rate_outcome does with it.

A win scores WIN_BASE plus the HP it ended with (potions and max HP counted in HP, a turn costing TURN_COST), as a share of the starting HP.
A loss scores minus the share of the enemies' HP that is left, plus LOSS_TURN_BONUS for each turn it lasted.
Run from scripts/: python -m pytest agents/Tests/test_outcome.py"""
from __future__ import annotations
import pytest

from sts2_lite.combat import CombatSimulator
from sts2_lite.enemy import Enemy
from sts2_lite.potion import Potion, PotionId
from sts2_lite.status import StatusId, StatusInstance
from agents.sts2_MCTS.outcome_score import dormant_hp as _dormant_hp
from test_mcts import make_state, new_mcts, primed, strike
from agents.sts2_MCTS.params import DEFAULT_CONFIG, SearchConfig

PRICED = SearchConfig().tuned(gated=False)       # potions priced in HP (RewardParams.potion_bonus): what the search used before the potion gate


# ---------------------------------------------------------------- builders
def enemy(hp, max_hp=60, enemy_id="E0", minion=False):
    e = Enemy()
    e.max_hp, e.current_hp, e.enemy_id = max_hp, hp, enemy_id
    e.attack_damage, e.num_attacks = 0, 0
    e.is_minion = minion
    return e

def segment(place, hp, max_hp=50):
    """A living Decimillipede segment (place: FRONT, MIDDLE or BACK)."""
    e = enemy(hp, max_hp, f"DECIMILLIPEDE_SEGMENT_{place}_0")
    e.status = {StatusId.REATTACH: StatusInstance(StatusId.REATTACH, 25)}
    return e

def dead_segment(place, max_hp=50):
    """A killed one, waiting to reattach."""
    return Enemy.dormant_segment(f"DECIMILLIPEDE_SEGMENT_{place}", 9, max_hp)

def fight(*enemies, dormant=(), player_hp=0, turn=0):
    """A fight of these enemies, rated for a searcher that began it with them at the given HP. By default the player is dead on turn 0."""
    cs = make_state([])
    cs.enemies = list(enemies)
    cs.dormant = list(dormant)
    cs.player.current_hp = player_hp
    cs.turn_number = turn
    return cs

def rate(cs, root=None, starting_hp=None):
    """Rate `cs` with a searcher whose fight began at `root` (default: `cs` as it is)."""
    mcts = primed(root or cs, starting_hp=starting_hp)
    return mcts._rate_outcome(cs)

def progress(cs, root=None):
    return primed(root or cs)._enemy_progress_left(cs)

def won(hp=50, max_hp=50, turns=3, potions=(), start=50, start_max=50, config=None):
    """Score of a win ending at `hp`/`max_hp` for a fight begun at `start`/`start_max`."""
    cs = make_state([])
    cs.enemies[0].current_hp = 0
    cs.player.current_hp, cs.player.max_hp, cs.turn_number = hp, max_hp, turns
    cs.player.potions = [Potion(p, i) for i, p in enumerate(potions)]
    mcts = primed(cs, new_mcts(config), starting_hp=start)
    mcts._starting_max_hp = start_max
    return mcts._rate_outcome(cs)


# ---------------------------------------------------------------- _enemy_progress_left
def test_all_enemy_hp_is_left_at_the_start():
    assert progress(fight(enemy(60))) == 1.0

def test_nothing_is_left_when_every_enemy_is_dead():
    root = fight(enemy(60))
    assert progress(fight(enemy(0)), root) == 0.0

def test_damage_dealt_is_the_share_of_the_fights_hp():
    root = fight(enemy(60))
    assert progress(fight(enemy(45)), root) == pytest.approx(0.75)

def test_enemies_count_together():
    root = fight(enemy(60, enemy_id="A"), enemy(20, 20, "B"))
    assert progress(fight(enemy(30, enemy_id="A"), enemy(10, 20, "B")), root) == pytest.approx(40 / 80)

def test_minions_are_not_counted_in_the_total_or_in_what_is_left():
    root = fight(enemy(60), enemy(30, enemy_id="M", minion=True))
    assert primed(root)._expected_total_hp == 60
    assert progress(fight(enemy(60), enemy(30, enemy_id="M", minion=True)), root) == 1.0

def test_a_phrog_parasite_counts_the_wrigglers_it_will_release():
    root = fight(enemy(61, 61, "PHROG_PARASITE_0"))
    assert primed(root)._expected_total_hp == 61 + 4 * 19
    assert progress(root) == 1.0
    assert progress(fight(enemy(1, 61, "PHROG_PARASITE_0")), root) < 1.0


# ---------------------------------------------------------------- dormant Decimillipede segments
def three_segments(front=50, middle=50, back=50):
    return fight(segment("FRONT", front), segment("MIDDLE", middle), segment("BACK", back))

def test_a_killed_segment_is_only_partly_progress_it_comes_back_with_25_hp():
    root = three_segments()
    alive = three_segments(front=40)
    killed = fight(segment("MIDDLE", 50), segment("BACK", 50), dormant=[dead_segment("FRONT")])
    assert progress(killed, root) == pytest.approx((50 + 50 + 25) / 150)
    assert progress(killed, root) < progress(alive, root)      # a kill is still better than 10 damage

def test_killing_a_segment_at_full_hp_gains_less_than_its_hp():
    root = three_segments()
    killed = fight(segment("MIDDLE", 50), segment("BACK", 50), dormant=[dead_segment("FRONT")])
    assert 1.0 - progress(killed, root) == pytest.approx(25 / 150)

def test_a_segment_that_came_back_hurt_counts_what_it_has():
    root = three_segments()
    assert progress(fight(segment("FRONT", 25), segment("MIDDLE", 50), segment("BACK", 50)), root) == pytest.approx(125 / 150)

def test_every_dead_segment_counts_while_one_is_alive():
    root = three_segments()
    two_dead = fight(segment("BACK", 30), dormant=[dead_segment("FRONT"), dead_segment("MIDDLE")])
    assert progress(two_dead, root) == pytest.approx((30 + 25 + 25) / 150)

def test_a_dormant_segment_cannot_return_more_than_its_max_hp():
    cs = fight(segment("BACK", 5), dormant=[dead_segment("FRONT", max_hp=10)])
    assert _dormant_hp(cs) == 10

def test_dead_segments_count_for_nothing_once_the_last_living_one_is_gone():
    """ReattachPower revives a segment only while another one lives: with none left the fight is over."""
    assert _dormant_hp(fight(dormant=[dead_segment("FRONT"), dead_segment("MIDDLE")])) == 0
    assert _dormant_hp(fight(segment("BACK", 0), dormant=[dead_segment("FRONT")])) == 0

def test_a_minion_alone_does_not_keep_the_dead_segments_coming_back():
    assert _dormant_hp(fight(enemy(10, enemy_id="M", minion=True), dormant=[dead_segment("FRONT")])) == 0

def test_dormant_enemies_without_reattach_add_nothing():
    other = enemy(0, enemy_id="OTHER")
    assert _dormant_hp(fight(segment("BACK", 30), dormant=[other])) == 0

def test_the_search_sees_a_real_kill_as_a_segment_that_comes_back():
    """Through the simulator: Strike a nearly dead segment while the others live."""
    cs = fight(segment("FRONT", 6), segment("MIDDLE", 50), segment("BACK", 50), player_hp=50, turn=1)
    cs.player.hand = [strike()]
    root_progress = progress(cs)
    sim = CombatSimulator(cs)
    sim.perform_action({"action": "play_card", "card_index": 0, "target": 0})
    assert len(cs.dormant) == 1 and len(cs.enemies) == 2
    assert progress(cs, root=fight(segment("FRONT", 50), segment("MIDDLE", 50), segment("BACK", 50))) == pytest.approx((50 + 50 + 25) / 150)
    assert root_progress < 1.0


# ---------------------------------------------------------------- losses
def test_a_loss_scores_minus_the_share_of_enemy_hp_left():
    root = fight(enemy(60))
    assert rate(fight(enemy(15)), root) == pytest.approx(-0.25)

def test_less_enemy_hp_left_is_a_better_loss():
    root = fight(enemy(60))
    assert rate(fight(enemy(10)), root) > rate(fight(enemy(30)), root) > rate(fight(enemy(60)), root)

def test_a_killed_segment_is_a_better_loss_than_an_untouched_one_but_not_by_its_whole_hp():
    root = three_segments()
    untouched = rate(three_segments(), root)
    killed = rate(fight(segment("MIDDLE", 50), segment("BACK", 50), dormant=[dead_segment("FRONT")]), root)
    assert killed > untouched
    assert killed - untouched == pytest.approx(25 / 150)

def test_a_dormant_segment_makes_a_loss_worse_than_ignoring_it():
    root = three_segments()
    with_dormant = fight(segment("MIDDLE", 50), segment("BACK", 50), dormant=[dead_segment("FRONT")])
    without = fight(segment("MIDDLE", 50), segment("BACK", 50))
    assert rate(with_dormant, root) < rate(without, root)

def test_when_every_enemy_died_with_the_player_it_is_a_plain_loss():
    root = fight(enemy(60))
    assert rate(fight(enemy(0)), root) == -1.0

def test_the_plain_loss_is_below_any_loss_that_hurt_the_enemy():
    root = fight(enemy(60), enemy(60, enemy_id="E1"))
    assert rate(fight(enemy(0), enemy(0, enemy_id="E1")), root) < rate(fight(enemy(59), enemy(60, enemy_id="E1")), root)

def test_lasting_longer_scores_a_little_better_in_a_loss():
    root = fight(enemy(60))
    early, late = rate(fight(enemy(30), turn=2), root), rate(fight(enemy(30), turn=7), root)
    assert late - early == pytest.approx(5 * DEFAULT_CONFIG.reward.loss_turn_bonus)

def test_an_unfinished_fight_is_rated_like_a_loss():
    cs = fight(enemy(40), player_hp=30, turn=DEFAULT_CONFIG.max_rollout_turns)
    root = fight(enemy(60))
    assert rate(cs, root) == pytest.approx(-40 / 60 + DEFAULT_CONFIG.reward.loss_turn_bonus * DEFAULT_CONFIG.max_rollout_turns)


# ---------------------------------------------------------------- wins
def test_a_win_scores_the_hp_it_ended_with_over_the_starting_hp():
    assert won(hp=40, turns=0, start=50) == pytest.approx(DEFAULT_CONFIG.reward.win_base + 40 / 50)

def test_less_hp_lost_is_a_better_win():
    assert won(hp=50) > won(hp=35) > won(hp=1)

def test_each_hp_is_worth_the_same():
    assert won(hp=50) - won(hp=40) == pytest.approx(won(hp=20) - won(hp=10))

def test_each_turn_costs_turn_cost_hp():
    assert won(turns=2) - won(turns=3) == pytest.approx(DEFAULT_CONFIG.reward.turn_cost / 50)

def test_a_kept_potion_is_worth_its_hp():
    kept = won(hp=30, potions=[PotionId.FIRE_POTION], config=PRICED) - won(hp=30, config=PRICED)
    assert kept == pytest.approx(DEFAULT_CONFIG.reward.default_potion_bonus / 50)
    assert DEFAULT_CONFIG.reward.default_potion_bonus == 16

def test_a_potion_with_its_own_value_is_worth_that_value():
    potion = next(iter(DEFAULT_CONFIG.reward.potion_bonus))
    assert won(hp=30, potions=[potion], config=PRICED) - won(hp=30, config=PRICED) == pytest.approx(DEFAULT_CONFIG.reward.potion_bonus[potion] / 50)

def test_potions_add_up():
    two = won(hp=30, potions=[PotionId.FIRE_POTION, PotionId.FIRE_POTION], config=PRICED) - won(hp=30, config=PRICED)
    assert two == pytest.approx(2 * DEFAULT_CONFIG.reward.default_potion_bonus / 50)

# gated (the default): a potion is not priced in HP, a kept one only breaks ties
def test_gated_a_kept_potion_is_worth_only_the_tie_break():
    kept = won(hp=30, potions=[PotionId.FIRE_POTION]) - won(hp=30)
    assert kept == pytest.approx(DEFAULT_CONFIG.potions.kept_potion_bonus / 50)
    assert 0 < DEFAULT_CONFIG.potions.kept_potion_bonus < 1

def test_gated_every_potion_is_worth_the_same():
    """The per-potion prices (Ambergris 45, Potion-Shaped Rock 2) are not used: deciding to drink is the gate's job."""
    assert won(hp=30, potions=[PotionId.AMBERGRIS]) == pytest.approx(won(hp=30, potions=[PotionId.POTION_SHAPED_ROCK]))

def test_a_max_hp_gained_is_worth_two_hp():
    assert won(hp=30, max_hp=51) - won(hp=30, max_hp=50) == pytest.approx(DEFAULT_CONFIG.reward.max_hp_scaling / 50)
    assert DEFAULT_CONFIG.reward.max_hp_scaling == 2.0

def test_a_max_hp_lost_costs_two_hp():
    assert won(hp=30, max_hp=48) - won(hp=30, max_hp=50) == pytest.approx(-2 * DEFAULT_CONFIG.reward.max_hp_scaling / 50)

def test_a_kept_potion_is_the_same_as_its_value_in_hp():
    assert won(hp=30, potions=[PotionId.FIRE_POTION], turns=3, config=PRICED) == pytest.approx(won(hp=30 + DEFAULT_CONFIG.reward.default_potion_bonus, turns=3, config=PRICED))

def test_dead_segments_left_do_not_change_a_win():
    """A win is rated on HP only: enemies that were never beaten cannot appear in it."""
    cs = make_state([])
    cs.enemies = [segment("BACK", 0)]
    cs.dormant = [dead_segment("FRONT")]
    cs.player.current_hp = 40
    cs.turn_number = 3
    plain = make_state([])
    plain.enemies[0].current_hp = 0
    plain.player.current_hp = 40
    plain.turn_number = 3
    assert rate(cs, starting_hp=50) == pytest.approx(rate(plain, starting_hp=50))


# ---------------------------------------------------------------- wins against losses
@pytest.mark.parametrize("enemy_left", [1, 5, 30, 60])
@pytest.mark.parametrize("turns", [0, 10, DEFAULT_CONFIG.max_rollout_turns, 10 * DEFAULT_CONFIG.max_rollout_turns])
def test_every_loss_scores_below_every_win(enemy_left, turns):
    root = fight(enemy(60))
    worst_win = won(hp=1, turns=DEFAULT_CONFIG.max_rollout_turns, start=50)
    assert rate(fight(enemy(enemy_left), turn=turns), root) < worst_win

def test_the_worst_win_still_beats_the_best_unfinished_fight():
    root = fight(enemy(60))
    best_loss = rate(fight(enemy(1), player_hp=50, turn=DEFAULT_CONFIG.max_rollout_turns), root)
    assert won(hp=1, turns=DEFAULT_CONFIG.max_rollout_turns, start=50) > best_loss


def _won_with_tail(used, hp=30, final_fight=False):
    from sts2_lite.relic import RelicId, RelicInstance
    cs = make_state([])
    cs.enemies[0].current_hp = 0
    cs.player.current_hp, cs.player.max_hp, cs.turn_number, cs.final_fight = hp, 50, 3, final_fight
    cs.player.relics[RelicId.LIZARD_TAIL] = RelicInstance(RelicId.LIZARD_TAIL, used=used)
    return primed(cs, new_mcts(), starting_hp=50)._rate_outcome(cs)

def test_an_unused_lizard_tail_counts_half_the_max_hp_at_the_end_of_a_won_fight():
    assert _won_with_tail(False) - _won_with_tail(True) == pytest.approx(DEFAULT_CONFIG.reward.lizard_tail_share * 50 / 50)
    assert DEFAULT_CONFIG.reward.lizard_tail_share == 0.5

def test_a_lizard_tail_is_worth_nothing_in_the_last_fight():
    assert _won_with_tail(False, final_fight=True) == pytest.approx(_won_with_tail(True, final_fight=True))


# ---------------------------------------------------------------- the Test Subject: three forms
def _subject(hp, status=(StatusId.ADAPTABLE,)):
    e = enemy(hp, 111, "TEST_SUBJECT_0")
    e.status = {s: StatusInstance(s, 1) for s in status}
    return e

def _subject_fight(*enemies, dormant=()):
    cs = fight(*enemies, dormant=dormant, player_hp=40)
    cs.ascension = 10
    return cs

def test_a_test_subject_counts_the_forms_it_has_still_to_come_in_the_fight_total():
    from agents.sts2_MCTS.outcome_score import expected_total_hp
    assert expected_total_hp(_subject_fight(_subject(111))) == 111 + 212 + 313

def test_killing_the_first_form_of_the_test_subject_is_progress_not_the_end():
    start = _subject_fight(_subject(111))
    killed = _subject_fight(dormant=[Enemy.lie_dead_subject(_subject(0))])
    wounded = _subject_fight(_subject(50))
    total = 111 + 212 + 313
    assert progress(start) == 1.0
    assert progress(killed, root=start) == pytest.approx((212 + 313) / total)           # the dead form is gone, the next two are still to beat
    assert progress(wounded, root=start) > progress(killed, root=start)
    assert rate(killed, root=start) > rate(wounded, root=start) > rate(start, root=start)  # more of the fight done is a better line

def test_the_second_form_is_read_off_its_powers():
    second = _subject(150, status=(StatusId.PAINFUL_STABS,))
    start = _subject_fight(_subject(111))
    assert progress(_subject_fight(second), root=start) == pytest.approx((150 + 313) / (111 + 212 + 313))


# ---------------------------------------------------------------- the Axebot: Stock brings it back
def _axebot(hp, lives):
    e = enemy(hp, 82, "AXEBOT_0")
    e.status = {StatusId.STOCK: StatusInstance(StatusId.STOCK, lives)} if lives else {}
    return e

def test_an_axebot_counts_the_lives_it_has_still_to_come_in_the_fight_total():
    from agents.sts2_MCTS.outcome_score import expected_total_hp
    assert expected_total_hp(fight(_axebot(82, 2), player_hp=40)) == 82 * 3

def test_killing_an_axebot_that_comes_back_is_progress_not_a_worse_state():
    start = fight(_axebot(82, 2), player_hp=40)
    wounded = fight(_axebot(20, 2), player_hp=40)
    killed = fight(_axebot(82, 1), player_hp=40)              # the Stock power summons the next one at once
    assert progress(start, root=start) == 1.0
    assert progress(killed, root=start) == pytest.approx(164 / 246)
    assert progress(wounded, root=start) == pytest.approx((20 + 164) / 246)
    assert progress(killed, root=start) < progress(wounded, root=start)      # less of the fight left
    assert rate(killed, root=start) > rate(start, root=start)


# ---------------------------------------------------------------- gold and stolen cards
def won_with(starting_gold=0, config=None, **player):
    """The score of a win at 50/50 HP in 3 turns, for a fight that began with `starting_gold`; `player` sets attributes of the player at the end."""
    cs = make_state([])
    cs.enemies[0].current_hp = 0
    cs.player.current_hp, cs.player.max_hp, cs.turn_number = 50, 50, 3
    for name, value in player.items():
        setattr(cs.player, name, value)
    mcts = primed(cs, new_mcts(config), starting_hp=50)
    mcts._starting_max_hp, mcts._starting_gold = 50, starting_gold
    return mcts._rate_outcome(cs)

def test_gold_is_priced_in_hp_at_ten_gold_to_the_point():
    base = won_with()
    assert won_with(gold=30) == pytest.approx(base + 3 / 50)           # 30 gold are 3 HP, as a share of the 50 HP the fight began with
    assert won_with(starting_gold=100, gold=70) == pytest.approx(base - 3 / 50)      # Seal of Gold or a Gremlin Merc took 30

def test_the_gold_value_is_a_setting():
    base = won_with(config=SearchConfig().tuned(gold_per_hp=5.0))
    assert won_with(config=SearchConfig().tuned(gold_per_hp=5.0), gold=30) == pytest.approx(base + 6 / 50)
    off = won_with(config=SearchConfig().tuned(gold_per_hp=0.0))
    assert won_with(config=SearchConfig().tuned(gold_per_hp=0.0), gold=999) == off      # 0 switches gold off

def test_gold_handed_back_as_a_reward_and_royalties_count_when_the_fight_is_won():
    base = won_with()
    assert won_with(gold_returned=40) == pytest.approx(base + 4 / 50)
    cs_status = {StatusId.ROYALTIES: StatusInstance(StatusId.ROYALTIES, 30)}
    assert won_with(status=cs_status) == pytest.approx(base + 3 / 50)

def test_a_card_the_hopper_got_away_with_costs_ten_hp():
    base = won_with()
    assert won_with(cards_stolen=1) == pytest.approx(base - 10 / 50)
    assert won_with(cards_stolen=-1) == pytest.approx(base + 10 / 50)       # one it was carrying from before the search, taken back
    assert won_with(config=SearchConfig().tuned(stolen_card_hp=4.0), cards_stolen=1) == pytest.approx(won_with(config=SearchConfig().tuned(stolen_card_hp=4.0)) - 4 / 50)

def test_killing_a_gremlin_with_the_heist_and_a_hopper_with_the_swipe_gives_them_back():
    cs = make_state([])
    thief = enemy(0, 30, "FAT_GREMLIN_0")
    thief.status = {StatusId.HEIST: StatusInstance(StatusId.HEIST, 40)}
    hopper = enemy(0, 30, "THIEVING_HOPPER_0")
    hopper.status = {StatusId.SWIPE: StatusInstance(StatusId.SWIPE, 1)}
    cs.enemies = [thief, hopper]
    CombatSimulator(cs).resolve_deaths()
    assert cs.player.gold_returned == 40 and cs.player.cards_stolen == -1

def test_a_hopper_that_takes_a_card_adds_to_the_count():
    from sts2_lite.enemy_moves.act2_hive import _steal_a_card
    cs = make_state([])
    cs.player.draw_pile, cs.player.discard_pile = [strike()], []
    hopper = enemy(30, 30, "THIEVING_HOPPER_0")
    cs.enemies = [hopper]
    _steal_a_card(hopper, CombatSimulator(cs))
    assert cs.player.cards_stolen == 1 and hopper.status_amount(StatusId.SWIPE) == 1 and not cs.player.draw_pile


def test_what_a_win_leaves_in_the_deck_is_priced_in_hp():
    base = won_with()
    stack = lambda sid, n: {sid: StatusInstance(sid, n)}
    assert won_with(status=stack(StatusId.FORBIDDEN_GRIMOIRE, 2)) == pytest.approx(base + 20 / 50)      # two card removals
    assert won_with(status=stack(StatusId.IMPROVEMENT, 1)) == pytest.approx(base + 6 / 50)              # one random upgrade
    assert won_with(status=stack(StatusId.THE_HUNT, 1)) == pytest.approx(base + 6 / 50)                 # one extra card reward

def test_the_deck_values_are_settings():
    config = SearchConfig().tuned(card_removal_hp=4.0, card_upgrade_hp=0.0)
    base = won_with(config=config)
    assert won_with(config=config, status={StatusId.FORBIDDEN_GRIMOIRE: StatusInstance(StatusId.FORBIDDEN_GRIMOIRE, 1)}) == pytest.approx(base + 4 / 50)
    assert won_with(config=config, status={StatusId.IMPROVEMENT: StatusInstance(StatusId.IMPROVEMENT, 1)}) == pytest.approx(base)


def test_each_deck_card_that_grows_has_its_own_value():
    base = won_with()
    assert won_with(permanent_growths={"THE_SCYTHE": 2}) == pytest.approx(base + 8 / 50)
    assert won_with(permanent_growths={"GENETIC_ALGORITHM": 1}) == pytest.approx(base + 4 / 50)
    assert won_with(permanent_growths={"GOOPY": 3}) == pytest.approx(base + 3 / 50)         # one HP for each Defend played
    assert won_with(config=SearchConfig().tuned(goopy_growth_hp=2.0), permanent_growths={"GOOPY": 3}) == pytest.approx(base + 6 / 50)
