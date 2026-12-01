"""Everything that talks to the live game through cli-anything-sts2: read its state, send it an action.
The loop and the combat code only ever go through a GameClient, so a test can hand them a scripted one instead."""
from __future__ import annotations
import json
import re
import subprocess
import sys
import time
from pathlib import Path

from sts2_lite.selection import game_index

CLI = "cli-anything-sts2"
POLL_SECONDS = 0.4              # between state reads while the game is busy or it is not the agent's turn
FAST_POLL_SECONDS = 0.15        # between state reads while a fight is starting or a turn is changing: the next state is what the agent is waiting for
NOT_IN_FIGHT_SECONDS = 0.3      # between state reads while the game shows nothing the agent decides on (a loading screen)
SETTLE_READS = 3                # identical reads in a row before a state is trusted
SETTLE_INTERVAL = 0.25          # seconds between those reads
STATE_READ_TRIES, STATE_READ_WAIT = 6, 2.0     # an empty reply from the bridge is retried for about ten seconds
CARDS_OWED_READS = 20           # reads (about 5 s) a card in limbo is waited for; a count that never matches (the sim and the game disagree) is not worth a longer wait
ACTION_TIMEOUT = 8.0            # seconds to wait for the game to react to a play_card / end_turn

HARNESS = Path(__file__).resolve().parents[2] / "cli-anything-sts2" / "agent-harness"      # the package of the CLI, which is only an HTTP client of the bridge mod
DIRECT_COMMANDS = {"discard-potion": ("discard_potion", ("slot",)), "card-reward-alternative": ("card_reward_alternative", ("option_id",))}
BRIDGE_URL = "http://localhost:15526"       # the CLI's default

def in_process_reader(base_url : str = BRIDGE_URL, timeout : float = 10.0):
    """A function that reads the normalized state straight from the bridge mod, as `cli-anything-sts2 state` does, without starting a process
    (every read through the CLI pays for starting Python and importing the CLI, a good part of a second in a fight that has just begun).
    None when the CLI's package cannot be imported: the reads then go through the CLI."""
    try:
        if str(HARNESS) not in sys.path:
            sys.path.append(str(HARNESS))
        from cli_anything.slay_the_spire_ii.core.state_adapter import normalize_state
        from cli_anything.slay_the_spire_ii.utils.sts2_backend import Sts2RawClient
    except Exception:                       # noqa: BLE001
        return None
    raw = Sts2RawClient(base_url=base_url, timeout=timeout)
    return lambda: json.loads(json.dumps(normalize_state(raw.get_state(format="json"))))      # the round trip gives what the CLI's output parses to

def dump(game_state : dict) -> str:
    return json.dumps(game_state, sort_keys=True)

def pile_total(game_state : dict) -> int:
    """Cards in the hand and the three piles. A card being played or auto-played sits in none of them."""
    player = game_state.get("player") or {}
    return len(game_state.get("hand") or []) + sum(player.get(k, 0) or 0 for k in ("draw_pile_count", "discard_pile_count", "exhaust_pile_count"))


class GameClient:
    """The live game: `get_state` reads it, `act` sends it an action, and the rest are the waiting and clicking that go with them."""

    def __init__(self, in_process : bool = True):
        self.picked_on_screen = []      # game indices already selected on an "up to N" pile screen (Neow's Fury)
        self.read_in_process = in_process_reader() if in_process else None

    def console(self, command : str) -> dict:
        """Run a developer-console command in the game ("heal 999", "instant") through the bridge's `console` action (the mod must be the build that has it).
        Returns {"status": "ok" | "error", "message": ...}."""
        try:
            if str(HARNESS) not in sys.path:
                sys.path.append(str(HARNESS))
            from cli_anything.slay_the_spire_ii.utils.sts2_backend import Sts2RawClient
            return Sts2RawClient(base_url=BRIDGE_URL, timeout=10.0).post_action("console", command=command)
        except Exception as error:                  # noqa: BLE001  an old mod answers "Unknown action"; the bridge being away is no reason to stop a run
            return {"status": "error", "message": f"{type(error).__name__}: {error}"}

    def post(self, action : str, **payload) -> dict:
        """Send an action straight to the bridge, as the CLI's commands do (for the ones an older installed `cli-anything-sts2` does not have)."""
        try:
            if str(HARNESS) not in sys.path:
                sys.path.append(str(HARNESS))
            from cli_anything.slay_the_spire_ii.utils.sts2_backend import Sts2RawClient
            return Sts2RawClient(base_url=BRIDGE_URL, timeout=10.0).post_action(action, **payload)
        except Exception as error:                  # noqa: BLE001
            return {"status": "error", "message": f"{type(error).__name__}: {error}"}

    def command(self, *args : str):
        if args and args[0] in DIRECT_COMMANDS:         # an installed CLI from before these commands was missing them: "No such command 'discard-potion'"
            action, fields = DIRECT_COMMANDS[args[0]]
            print(self.post(action, **{name: (int(value) if name == "slot" else value) for name, value in zip(fields, args[1:])}))
            return None
        return subprocess.run([CLI, *args])

    ###
    ### Reading the game
    ###

    def get_state(self) -> dict:
        if self.read_in_process is not None:
            try:
                return self.read_in_process()
            except Exception:               # noqa: BLE001  the bridge did not answer or answered oddly: let the CLI read it (and say what is wrong)
                pass
        for attempt in range(STATE_READ_TRIES):
            result = subprocess.run([CLI, "state"], capture_output=True, text=True)
            try:
                return json.loads(result.stdout)
            except ValueError:              # the bridge was busy (a scene change) and sent nothing: ask again before giving up
                if attempt == STATE_READ_TRIES - 1:
                    raise
                time.sleep(STATE_READ_WAIT)

    def settled(self, game_state : dict, cards_owed : int | None = None) -> dict:
        """A card's cost is paid before its effect lands, and a turn starts in stages: take the first state that
        reads the same SETTLE_READS times in a row. `cards_owed`: a card being played, auto-played (Havoc) or exhausted
        (Toasty Mittens) is in limbo, and the game can pause there with the same state on every read: wait until the hand and piles hold
        the number of cards the sim expects."""
        stable = 1
        for _ in range(40 if cards_owed is None else CARDS_OWED_READS):
            time.sleep(SETTLE_INTERVAL)
            again = self.get_state()
            if dump(again) == dump(game_state):
                stable += 1
                if stable >= SETTLE_READS and (cards_owed is None or pile_total(again) == cards_owed or again.get("decision") != "combat_play"):
                    return again
            else:
                stable, game_state = 1, again
        return game_state

    def wait_for_change(self, before : str) -> bool:
        """After an action: wait until the game reports something other than `before`. False if it never does."""
        deadline = time.time() + ACTION_TIMEOUT
        while time.time() < deadline:
            time.sleep(FAST_POLL_SECONDS)
            if dump(self.get_state()) != before:
                return True
        return False

    ###
    ### Sending to the game
    ###

    def confirm_if_ready(self):
        """A picked card still has to be confirmed once the game allows it."""
        state = self.get_state()
        if not state.get("can_confirm"):
            return
        if state.get("decision") == "hand_select":
            self.command("combat-confirm-selection")
        elif state.get("decision") == "card_select":
            self.command("confirm-selection")

    def confirm_when_ready(self, seconds : float = 2.0) -> bool:
        """The game takes a moment to enable its Confirm button after the last pick: wait for it (True once confirmed). A pick screen whose picks the
        sim settled by itself never gets one, and this returns False after the wait."""
        deadline = time.time() + seconds
        while True:
            if self.get_state().get("can_confirm"):
                self.confirm_if_ready()
                return True
            if time.time() >= deadline:
                return False
            time.sleep(0.3)

    def auto_pick(self, game_state : dict):
        """The sim settled a pick by itself because every card on offer was the same (Armaments with two Defends), but the
        game still shows the screen: select the first card and confirm."""
        hand = game_state.get("decision") == "hand_select"
        command = "combat-select-card" if hand else "select-card"
        cards = game_state["cards"]
        match = re.search(r"Choose (\d+) cards?", game_state.get("prompt") or "")
        wanted = min(int(match.group(1)) if match else 1, len(cards))      # Foregone Conclusion: two cards from the draw pile
        for i in range(wanted):
            # the hand screen drops a picked card and renumbers the rest, so its first card is the next one; a pile screen keeps its list
            self.command(command, str(cards[0]["index"] if hand else cards[i]["index"]))
        self.confirm_if_ready()

    def act(self, action : dict, game_state : dict | None = None, picking_more : bool = False):
        """`picking_more`: the sim still waits for a pick after this action, so the screen must not be confirmed yet."""
        if action["action"] == "end_turn":
            self.command("end-turn")
        if action["action"] == "use_potion":
            command = ["use-potion", str(action["slot"])]        # the command's format is a guess: check it once on a real run
            if "target_name" in action:
                command += ["--target", action["target_name"]]
            self.command(*command)
        if action["action"] == "choose_card":
            # both kinds of screen number only the selectable cards, in the game's own order: find the card there
            # the in-combat hand screen drops a picked card from its list and renumbers the rest, so earlier picks must not be skipped there;
            # a pile screen keeps its list, and the picked indices stay
            index = game_index(action, game_state["cards"], skip=self.picked_on_screen if action.get("pile", "hand") != "hand" else ())
            if index is None:
                print("card", action["card_id"], "is not in the game's list - pick it in the game")
                self.pick_missed = True         # the sim chose a card it only guessed was there: this step cannot be compared
                return
            command = "combat-select-card" if action.get("pile", "hand") == "hand" else "select-card"
            self.command(command, str(index))
            self.picked_on_screen.append(index)
            if not picking_more:
                self.picked_on_screen.clear()
                self.confirm_if_ready()
        if action["action"] == "confirm_choice":
            # stop an "up to N" pick with what is selected so far; a "choose a card" screen (Discovery) has no confirm: skip it
            self.picked_on_screen.clear()
            if game_state is not None and game_state.get("screen_type") == "choose":
                self.command("cancel-selection")
            else:
                self.confirm_if_ready()
        if action["action"] == "play_card":
            if "target_name" in action:
                self.command("play-card", str(action["card_index"]), "--target", action["target_name"])
            else:
                self.command("play-card", str(action["card_index"]))
