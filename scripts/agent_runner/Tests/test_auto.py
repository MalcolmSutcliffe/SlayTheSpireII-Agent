"""The auto runner's loop: recognising the menu and the end of a run, and stopping a stuck or endless one (no game, no CLI)."""
from __future__ import annotations
import json
import time

from agent_runner import auto


class FakeClient:
    def __init__(self, states):
        self.states, self.last, self.changed_at, self.commands = list(states), {}, time.time(), []

    def get_state(self):
        self.last = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return self.last

    def command(self, *args):
        self.commands.append(args)


class FakeManager:
    def __init__(self, client):
        self.client = client
        self.combat = type("C", (), {"decisions": 0, "kind_of": lambda self, s: "away", "ended": None, "fight_floor": None})()

    def tick(self):
        self.client.get_state()


def test_the_menu_and_game_over_are_recognised():
    assert auto.on_menu({"type": "status", "decision": "menu"})
    assert not auto.on_menu({"type": "decision", "decision": "combat_play"})
    assert auto.game_over({"type": "decision", "decision": "game_over"})
    assert not auto.game_over({"decision": "map_select"})

def test_play_until_over_stops_at_the_game_over_screen():
    client = FakeClient([{"decision": "map_select"}, {"decision": "combat_play"}, {"decision": "game_over"}])
    assert auto.play_until_over(FakeManager(client), client) == "over"
    assert client.states == [{"decision": "game_over"}]

def test_a_run_whose_screen_never_changes_is_stalled(monkeypatch):
    monkeypatch.setattr(auto, "STALL_SECONDS", 0.0)
    client = FakeClient([{"decision": "map_select"}])
    client.changed_at = time.time() - 1
    assert auto.play_until_over(FakeManager(client), client) == "stalled"

def test_a_run_that_takes_too_long_is_stopped():
    client = FakeClient([{"decision": "map_select"}])
    client.changed_at = time.time() + 1000
    assert auto.play_until_over(FakeManager(client), client, seconds=0.0) == "timeout"

def test_return_to_menu_presses_the_button_until_the_menu_shows(monkeypatch):
    monkeypatch.setattr(auto.time, "sleep", lambda s: None)
    client = FakeClient([{"decision": "game_over"}, {"decision": "game_over"}, {"decision": "menu"}])
    assert auto.return_to_menu(client)
    assert client.commands == [("return-to-main-menu",), ("return-to-main-menu",)]

def test_start_run_sends_the_character_at_ascension_zero(monkeypatch):
    monkeypatch.setattr(auto.time, "sleep", lambda s: None)
    client = FakeClient([{"decision": "menu"}, {"decision": "map_select"}])
    assert auto.start_run(client, "DEFECT")
    assert client.commands[0] == ("start-game", "--character", "DEFECT", "--ascension", "0")

def test_differences_are_counted_without_their_numbers(tmp_path):
    (tmp_path / "mismatches.jsonl").write_text("\n".join(json.dumps({"differences": [f"enemy 0 hp: sim {n}, game {n + 1}"]}) for n in (5, 9)) + "\n")
    (tmp_path / "run_mismatches.jsonl").write_text(json.dumps({"message": "gold 3"}) + "\n")
    kinds = auto.difference_kinds(tmp_path)
    assert kinds["enemy # hp: sim #, game #"] == 2 and kinds["gold #"] == 1


class ConsoleClient(FakeClient):
    def __init__(self, states, replies=()):
        super().__init__(states)
        self.replies, self.sent = list(replies), []

    def console(self, command):
        self.sent.append(command)
        return self.replies.pop(0) if self.replies else {"status": "ok", "message": ""}


def test_instant_mode_is_toggled_back_on_if_it_was_on():
    client = ConsoleClient([{}], [{"status": "ok", "message": "Instant mode off"}, {"status": "ok", "message": "INSTANT MODE ACTIVE"}])
    assert "ACTIVE" in auto.instant_mode(client)
    assert client.sent == ["instant", "instant"]

def fight(hp, block, attack=20):
    from types import SimpleNamespace as N
    return N(player=N(current_hp=hp, max_hp=80, block=block), enemies=[N(current_hp=30, attack_damage=attack, num_attacks=1, is_minion=False)])

def test_danger_is_a_turn_that_would_kill_through_the_block():
    assert auto.in_danger(fight(hp=12, block=0))
    assert not auto.in_danger(fight(hp=12, block=15))
    assert not auto.in_danger(fight(hp=60, block=0))

def make_saver(client, hp, max_hp):
    agent = type("A", (), {"get_combat_action": lambda self, cs, t=None: {"action": "end_turn"}, "name": "x"})()
    state = fight(hp=hp, block=0)
    state.player.max_hp = max_hp
    return auto.LifeSaver(agent, client), state

def test_the_life_saver_raises_max_hp_first_and_the_sim_sees_it():
    client = ConsoleClient([{}])
    saver, state = make_saver(client, 10, 80)
    assert saver.get_combat_action(state) == {"action": "end_turn"}
    assert client.sent == ["maxhp 999"] and state.player.max_hp == 999 and state.player.current_hp == 929 and saver.name == "x"

def test_the_life_saver_heals_below_the_threshold_and_not_above():
    client = ConsoleClient([{}])
    saver, state = make_saver(client, 499, 999)
    saver.get_combat_action(state)
    assert client.sent == ["heal 999"] and state.player.current_hp == 999 and saver.heals == 1
    saver.get_combat_action(state)
    assert client.sent == ["heal 999"]

def test_a_failed_heal_does_not_change_the_sim():
    client = ConsoleClient([{}], [{"status": "error", "message": "no"}])
    saver, state = make_saver(client, 10, 999)
    saver.get_combat_action(state)
    assert state.player.current_hp == 10


def test_a_saved_run_is_abandoned_before_a_new_one_starts(monkeypatch):
    monkeypatch.setattr(auto.time, "sleep", lambda s: None)
    client = FakeClient([{"decision": "menu", "can_abandon_game": True}, {"decision": "menu", "can_abandon_game": True}, {"decision": "menu"}, {"decision": "map_select"}])
    assert auto.start_run(client, "DEFECT")
    assert [c[0] for c in client.commands] == ["abandon-game", "start-game"]


def test_danger_counts_strength_by_playing_the_enemy_turn_in_the_sim():
    from sts2_lite.Tests.card.test_card import make_state
    from sts2_lite.status import StatusId
    cs = make_state([], enemy_count=1, enemy_hp=30)
    enemy = cs.enemies[0]
    enemy.attack_damage, enemy.num_attacks = 12, 1
    cs.player.current_hp, cs.player.block = 19, 0
    assert not auto.in_danger(cs)                              # 12 damage, 19 HP
    enemy.apply_status(StatusId.STRENGTH, 8)                  # 20 damage: the rough estimate misses it, the sim does not
    assert auto.in_danger(cs)


def test_the_crystal_sphere_overlay_is_played_through_the_bridge(monkeypatch):
    from types import SimpleNamespace
    from agent_runner import run_manager
    monkeypatch.setattr(run_manager.time, "sleep", lambda s: None)
    posted = []
    state = {"type": "status", "decision": "overlay", "overlay": {"screen_type": "NCrystalSphereScreen"}}
    me = SimpleNamespace(report_unknowns=lambda s: None,
                         client=SimpleNamespace(get_state=lambda: state, post=lambda action, **kw: posted.append(action) or {"message": "ok"}))
    run_manager.RunManager.tick(me)
    assert posted == ["crystal_sphere_step"]


def test_return_to_menu_is_never_sent_during_a_fight():
    from agent_runner.auto import in_fight
    assert in_fight({"decision": "combat_play", "room_type": "elite"})
    assert in_fight({"decision": "hand_select", "room_type": "monster"})
    assert not in_fight({"decision": "map_select"}) and not in_fight({"decision": "menu"}) and not in_fight(None)
