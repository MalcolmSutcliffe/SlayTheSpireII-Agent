"""Reading the game: straight from the bridge mod when the CLI's package can be imported, through the CLI otherwise. Run from scripts/."""
from __future__ import annotations
import subprocess

from agent_runner import game_client
from agent_runner.game_client import GameClient


def fake_cli(monkeypatch, stdout='{"decision": "from the CLI"}'):
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=stdout)
    monkeypatch.setattr(game_client.subprocess, "run", run)
    return calls


def test_a_state_read_in_process_starts_no_process(monkeypatch):
    calls = fake_cli(monkeypatch)
    client = GameClient(in_process=False)
    client.read_in_process = lambda: {"decision": "in process"}
    assert client.get_state() == {"decision": "in process"} and calls == []

def test_a_failed_in_process_read_falls_back_to_the_cli(monkeypatch):
    calls = fake_cli(monkeypatch)
    client = GameClient(in_process=False)
    def refuse():
        raise OSError("the bridge did not answer")
    client.read_in_process = refuse
    assert client.get_state() == {"decision": "from the CLI"} and calls == [[game_client.CLI, "state"]]

def test_without_the_cli_package_the_reads_go_through_the_cli(monkeypatch):
    calls = fake_cli(monkeypatch)
    monkeypatch.setitem(game_client.sys.modules, "cli_anything.slay_the_spire_ii.core.state_adapter", None)     # an import of it now fails
    assert game_client.in_process_reader() is None
    client = GameClient()
    assert client.read_in_process is None and client.get_state() == {"decision": "from the CLI"}

def test_the_in_process_read_is_what_the_cli_prints(monkeypatch):
    """normalize_state, then the JSON round trip: the tuples and other non-JSON values come out as the CLI's output parses to."""
    reader = game_client.in_process_reader()
    if reader is None:
        return          # the CLI package is not on this machine
    from cli_anything.slay_the_spire_ii.utils import sts2_backend
    monkeypatch.setattr(sts2_backend.Sts2RawClient, "get_state", lambda self, format="json": {"state_type": "map", "run": {"act": 1, "floor": 3}, "player": {"hp": 70}})
    state = GameClient().get_state()
    assert state["context"]["floor"] == 3 and state["player"]["hp"] == 70


def test_settling_after_the_last_action_does_not_wait_for_cards_once_the_fight_is_over(monkeypatch):
    from agent_runner import game_client
    monkeypatch.setattr(game_client.time, "sleep", lambda s: None)
    client = game_client.GameClient(in_process=False)
    over = {"decision": "game_over"}
    client.get_state = lambda: over
    assert client.settled(over, cards_owed=17) == over


def test_commands_an_older_installed_cli_lacks_go_straight_to_the_bridge(monkeypatch):
    from agent_runner import game_client
    client = game_client.GameClient(in_process=False)
    sent = []
    client.post = lambda action, **payload: sent.append((action, payload)) or {"status": "ok"}
    monkeypatch.setattr(game_client.subprocess, "run", lambda *a, **k: sent.append(("cli", a)))
    client.command("discard-potion", "1")
    client.command("card-reward-alternative", "SACRIFICE")
    client.command("end-turn")
    assert sent[:2] == [("discard_potion", {"slot": 1}), ("card_reward_alternative", {"option_id": "SACRIFICE"})] and sent[2][0] == "cli"


def test_a_pick_screen_is_not_waited_on_for_a_pile_total(monkeypatch):
    from agent_runner import game_client
    monkeypatch.setattr(game_client.time, "sleep", lambda s: None)
    client = game_client.GameClient(in_process=False)
    pick = {"decision": "hand_select", "cards": [{"index": 0}]}      # the sim picked by itself (Burning Pact with only Defends); the game still shows the screen
    client.get_state = lambda: pick
    assert client.settled(pick, cards_owed=15) == pick


def test_an_automatic_pick_takes_as_many_cards_as_the_screen_asks_for():
    """Foregone Conclusion: "Choose 2 cards" from the draw pile; one pick changes nothing on the screen, so both must be sent before the confirmation."""
    sent = []
    client = GameClient(in_process=False)
    client.command = lambda *args: sent.append(args)
    client.confirm_if_ready = lambda: sent.append(("confirm",))
    pile = {"decision": "card_select", "prompt": "Choose 2 cards to put into your Hand.", "cards": [{"index": 0}, {"index": 1}, {"index": 2}]}
    client.auto_pick(pile)
    assert sent == [("select-card", "0"), ("select-card", "1"), ("confirm",)]
    sent.clear()
    client.auto_pick({**pile, "decision": "hand_select", "prompt": "Choose a card to Exhaust.", "cards": [{"index": 3}, {"index": 4}]})
    assert sent == [("combat-select-card", "3"), ("confirm",)]


def test_a_late_confirm_button_is_waited_for_not_replaced_by_another_pick(monkeypatch):
    client = GameClient(in_process=False)
    reads = [{"decision": "card_select", "can_confirm": False}, {"decision": "card_select", "can_confirm": False}, {"decision": "card_select", "can_confirm": True}]
    client.get_state = lambda: reads.pop(0) if len(reads) > 1 else reads[0]
    sent = []
    client.command = lambda *args: sent.append(args)
    monkeypatch.setattr(game_client.time, "sleep", lambda s: None)
    assert client.confirm_when_ready() is True and sent == [("confirm-selection",)]

def test_no_confirm_button_in_time_leaves_the_pick_to_the_caller(monkeypatch):
    client = GameClient(in_process=False)
    client.get_state = lambda: {"decision": "card_select", "can_confirm": False}
    client.command = lambda *args: (_ for _ in ()).throw(AssertionError("nothing to confirm"))
    clock = iter(range(0, 100))
    monkeypatch.setattr(game_client.time, "sleep", lambda s: None)
    monkeypatch.setattr(game_client.time, "time", lambda: next(clock))
    assert client.confirm_when_ready(seconds=2.0) is False


def test_an_empty_state_reply_is_asked_for_again(monkeypatch):
    replies = iter(["", "", '{"decision": "menu"}'])
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=next(replies))
    monkeypatch.setattr(game_client.subprocess, "run", run)
    monkeypatch.setattr(game_client.time, "sleep", lambda s: None)
    client = GameClient(in_process=False)
    assert client.get_state() == {"decision": "menu"} and len(calls) == 3
