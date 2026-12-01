from __future__ import annotations
import json
from pathlib import Path

from sts2_lite import rng
from sts2_lite.combat import CombatSimulator, CombatState

FIXTURE = Path(__file__).parent / "fixtures" / "headbutt_kill_gremlin_horn.json"


def test_a_kill_draws_for_gremlin_horn_before_headbutt_asks_for_its_card():
    """Game capture: Headbutt+ kills the Punch Construct, Gremlin Horn draws 1 card (from the old draw pile), and only then is the card
    put on top of the draw pile. The sim drew after the pick, so it drew the card that had just been put on top."""
    capture = json.loads(FIXTURE.read_text())
    for seed in range(20):
        rng.seed(seed)
        cs = CombatState.from_dict(capture["before"])
        sim = CombatSimulator(cs)
        for action in capture["actions"]:
            sim.perform_action(action)
        names = lambda pile: [c.card_id.name for c in pile]
        assert "BREAKTHROUGH" not in names(cs.player.hand)
        assert names(cs.player.draw_pile)[0] == "BREAKTHROUGH" or "BREAKTHROUGH" in names(cs.player.draw_pile)
        assert len(cs.player.hand) == 5 and len(cs.player.draw_pile) == 2
        assert {n for n in names(cs.player.hand)} & {"BULLY", "DEFEND_IRONCLAD"}


def test_free_skill_shown_costs_are_not_the_cards_own():
    """Game capture: Free Skill shows every Skill at 0; Hand Trick uses it up and Storm of Steel is back at its own cost 1."""
    capture = json.loads((Path(__file__).parent / "fixtures" / "free_skill_hand_trick.json").read_text())
    cs = CombatState.from_dict(capture["before"])
    sim = CombatSimulator(cs)
    for action in capture["actions"]:
        sim.perform_action(action)
    storm = next(c for c in cs.player.hand if c.card_id.name == "STORM_OF_STEEL")
    assert storm.current_cost(cs.player) == 1


def test_sly_given_by_hand_trick_is_read_from_the_card_text():
    """Game capture: Prepared+ shows "Sly." (Hand Trick gave it this turn). Survivor discards it, so it plays itself (draw 2, discard 2)."""
    capture = json.loads((Path(__file__).parent / "fixtures" / "sly_from_hand_trick_text.json").read_text())
    cs = CombatState.from_dict(capture["before"])
    assert cs.player.hand[0].sly
    sim = CombatSimulator(cs)
    for action in capture["actions"]:
        sim.perform_action(action)
    from sts2_lite.status import StatusId
    assert cs.player.status[StatusId.STRENGTH].amount == -5         # Survivor and the Sly Prepared+ were both played
    assert len(cs.player.discard_pile) == len(capture["after"]["discard"])


def test_mysterious_knight_war_chant_from_the_game_state():
    """Game capture: the Mysterious Knight (a Flail Knight) showed War Chant and gained 3 Strength; read from the state it had no move table."""
    capture = json.loads((Path(__file__).parent / "fixtures" / "mysterious_knight_war_chant.json").read_text())
    cs = CombatState.from_dict(capture["before"])
    sim = CombatSimulator(cs)
    for action in capture["actions"]:
        sim.perform_action(action)
    from sts2_lite.status import StatusId
    assert cs.enemies[0].status[StatusId.STRENGTH].amount == 9


def test_pull_from_below_reads_its_hit_count_from_the_text():
    """Game capture: Pull From Below shows "(Hits 2 times)": the Ethereal cards played so far are not on the bridge."""
    capture = json.loads((Path(__file__).parent / "fixtures" / "pull_from_below_hits.json").read_text())
    cs = CombatState.from_dict(capture["before"])
    sim = CombatSimulator(cs)
    for action in capture["actions"]:
        sim.perform_action(action)
    assert cs.enemies[0].current_hp == capture["after"]["enemies"][0]["hp"]


def test_doom_applied_this_turn_carries_to_the_next_step():
    from sts2_lite.status import StatusId
    capture = json.loads((Path(__file__).parent / "fixtures" / "pull_from_below_hits.json").read_text())
    old = CombatState.from_dict(capture["before"])
    old.player.doom_applied_this_turn = True
    new = CombatState.from_dict(capture["before"])
    new.carry_turn_counters(old)
    assert new.player.doom_applied_this_turn


def test_reaper_form_doom_counts_blocked_damage():
    """Game capture: Blight Strike (7) is fully blocked by the Queen; Reaper Form still adds Doom for it (14 in all)."""
    from sts2_lite.status import StatusId
    capture = json.loads((Path(__file__).parent / "fixtures" / "reaper_form_blocked.json").read_text())
    cs = CombatState.from_dict(capture["before"])
    sim = CombatSimulator(cs)
    for action in capture["actions"]:
        sim.perform_action(action)
    assert cs.enemies[1].status[StatusId.DOOM].amount == capture["after"]["enemies"][1]["status"]["DOOM"]


def test_a_bound_card_blocked_with_other_reasons_still_means_one_was_played():
    """Game capture: the reason reads "BlockedByHook, EnergyCostTooHigh" for Tactician+; a Bound card was played, so its Sly play is blocked too (energy stays 1)."""
    capture = json.loads((Path(__file__).parent / "fixtures" / "bound_sly_blocked.json").read_text())
    cs = CombatState.from_dict(capture["before"])
    assert cs.player.bound_played
    sim = CombatSimulator(cs)
    for action in capture["actions"]:
        sim.perform_action(action)
    assert cs.energy == capture["after"]["energy"]
