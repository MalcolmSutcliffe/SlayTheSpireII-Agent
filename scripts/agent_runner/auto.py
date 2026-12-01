"""Plays run after run against the live game without anyone at the keyboard, to collect engine mismatches and bugs.

    python -m agent_runner.auto --runs 20                  # 20 runs, cycling through all five characters at ascension 0
    python -m agent_runner.auto --runs 10 --characters DEFECT

Each run gets its own folder data/runs/<prefix>-<NNN>-<character>-a0/ (console.log, mismatches.jsonl, run_mismatches.jsonl, decisions.jsonl,
fights.jsonl), exactly as `python -m agent_runner <name> --decisions --fights` would keep it. A batch summary goes to data/runs/<prefix>-summary.jsonl
(one line per run) and is printed at the end with the most common differences. A run that crashes, stalls or takes too long is abandoned and the
batch goes on. The game must be on the main menu (or in a run, which is then played out first) with the bridge mod loaded."""
from __future__ import annotations
import argparse
import collections
import json
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

from agents.fast_agent import FastAgent
from agents.my_agent import MyAgent
from data_paths import RUNS

from .game_client import GameClient, dump
from .run_manager import RunManager
from .runner import Tee, run_paths

CHARACTERS = ("IRONCLAD", "SILENT", "DEFECT", "NECROBINDER", "REGENT")
ASCENSION = 0                       # self-play stays at ascension 0
MENU_WAIT_SECONDS = 90.0            # for the menu to show after a run ends, and for a run to begin after start-game
STALL_SECONDS = 300.0               # the same state on every read for this long: the run is stuck
RUN_SECONDS = 3 * 3600.0            # one run takes longer than this: abandon it


class WatchingClient(GameClient):
    """A GameClient that remembers the last state it read, so the loop knows when the game is over or stuck."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.last = {}
        self.changed_at = time.time()
        self._last_dump = ""

    def command(self, *args : str):
        started = time.time()
        result = super().command(*args)
        if time.time() - started > SLOW_TICK_SECONDS:
            print(f"slow command: {' '.join(args)} took {time.time() - started:.1f}s")
        return result

    def wait_for_change(self, before : str) -> bool:
        started = time.time()
        changed = super().wait_for_change(before)
        if time.time() - started > SLOW_TICK_SECONDS:
            print(f"slow wait_for_change: {time.time() - started:.1f}s (changed: {changed})")
        return changed

    def settled(self, game_state : dict, cards_owed : int | None = None) -> dict:
        started = time.time()
        state = super().settled(game_state, cards_owed)
        if time.time() - started > SLOW_TICK_SECONDS:
            from .game_client import pile_total
            player = state.get("player") or {}
            print(f"slow settled: {time.time() - started:.1f}s (cards owed {cards_owed}, the game holds {pile_total(state)}: hand {len(state.get('hand') or [])}, "
                  f"draw {player.get('draw_pile_count')}, discard {player.get('discard_pile_count')}, exhaust {player.get('exhaust_pile_count')}; {state.get('decision')} round {state.get('round')})")
        return state

    def get_state(self) -> dict:
        state = super().get_state()
        text = dump(state)
        if text != self._last_dump:
            self._last_dump, self.changed_at = text, time.time()
        self.last = state
        return state


SURVIVAL_HP = 999        # the agent gets this much max HP at the start of its first fight ...
HEAL_BELOW = 500        # ... and is healed to full whenever it is below this
DANGER_MARGIN = 5       # the cheap estimate below leaves out Strength, Weak and Vulnerable: heal when the HP is within this much of it
DANGER_SIMS = 3         # enemy turns played in the sim (they can be random); the player is in danger if any of them kills

def in_danger(combat_state) -> bool:
    """Whether ending the turn now would kill the player: the sim plays the enemies' turn on a copy of the state (Strength, Weak, Vulnerable, Poison and every
    other effect count), and a rough estimate from the intents' base damage is the fallback when the sim cannot."""
    player = combat_state.player
    through = sum(e.attack_damage * e.num_attacks for e in combat_state.enemies if e.current_hp > 0 and not e.is_minion) - player.block
    if through > 0 and player.current_hp <= through + DANGER_MARGIN:
        return True
    try:
        from sts2_lite.combat import CombatSimulator, CombatState
        for _ in range(DANGER_SIMS):
            copy = CombatState.deepcopy(combat_state)
            CombatSimulator(copy).perform_action({"action": "end_turn"})
            if copy.player.current_hp <= 0:
                return True
    except Exception:                       # noqa: BLE001  the estimate above already said no
        pass
    return False

class LifeSaver:
    """Wraps an agent: when it is about to end a turn that would kill it, the game's console heals the player first, and the sim's copy of the state
    gets the same HP, so the step is predicted from the healed state and is not reported as a mismatch. Everything else goes to the agent unchanged."""

    def __init__(self, agent, client):
        self.agent, self.client, self.heals = agent, client, 0

    def get_combat_action(self, combat_state, time_budget=None):
        player = combat_state.player
        if player.max_hp < SURVIVAL_HP - 100:
            result = self.client.console(f"maxhp {SURVIVAL_HP}")
            print(f"max hp: {result.get('status')} {result.get('message')} (max hp {player.max_hp})")
            if result.get("status") == "ok":
                player.current_hp += SURVIVAL_HP - player.max_hp        # GainMaxHp heals by the gain
                player.max_hp = SURVIVAL_HP
        elif player.current_hp < HEAL_BELOW:
            result = self.client.console(f"heal {player.max_hp}")
            print(f"heal: {result.get('status')} {result.get('message')} (hp {player.current_hp}/{player.max_hp})")
            if result.get("status") == "ok":
                self.heals += 1
                player.current_hp = player.max_hp
        return self.agent.get_combat_action(combat_state, time_budget)

    def __getattr__(self, name):
        return getattr(self.agent, name)

def instant_mode(client : WatchingClient) -> str:
    """Turn the game's instant mode on (the console's `instant` toggles it: if it answers that it turned it off, toggle again)."""
    result = client.console("instant")
    if "off" in str(result.get("message", "")).lower():
        result = client.console("instant")
    return f"{result.get('status')}: {result.get('message')}"

def on_menu(state : dict) -> bool:
    return state.get("decision") == "menu" or state.get("state_type") == "menu" or (state.get("raw") or {}).get("state_type") == "menu"

def game_over(state : dict) -> bool:
    return state.get("decision") == "game_over"

def won(folder : Path) -> bool:
    """The run beat the act 3 boss (fights.jsonl): the game-over screen says nothing of a win, and shows 0 HP after The Architect too."""
    path = folder / "fights.jsonl"
    if not path.exists():
        return False
    for line in open(path, encoding="utf-8"):
        try:
            f = json.loads(line)
        except ValueError:
            continue
        if f.get("room_type") == "boss" and f.get("act") == 3 and f.get("outcome") == "won":
            return True
    return False

def wait_until(client : WatchingClient, done, seconds : float, poll : float = 1.0, nudge=None) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if done(client.get_state()):
            return True
        if nudge is not None:
            nudge()
        time.sleep(poll)
    return False

def start_run(client : WatchingClient, character : str) -> bool:
    """A saved run (an abandoned or interrupted one) hides the Singleplayer button: it is abandoned first."""
    if client.get_state().get("can_abandon_game"):
        client.command("abandon-game")
        if not wait_until(client, lambda s: not s.get("can_abandon_game"), MENU_WAIT_SECONDS):
            return False
    client.command("start-game", "--character", character, "--ascension", str(ASCENSION))
    return wait_until(client, lambda s: not on_menu(s), MENU_WAIT_SECONDS)

def return_to_menu(client : WatchingClient) -> bool:
    """From the game-over screen (or any screen of a run being abandoned) back to the main menu."""
    def nudge():
        if in_fight(client.last):
            return              # return-to-main-menu sent during a fight freezes the game (seen twice): only from the other screens
        client.command("return-to-main-menu")
    return wait_until(client, on_menu, MENU_WAIT_SECONDS, poll=3.0, nudge=nudge)


def in_fight(state : dict | None) -> bool:
    state = state or {}
    return str(state.get("decision") or state.get("state_type") or "").startswith(("combat", "hand_select")) or state.get("room_type") in ("monster", "elite", "boss") and not game_over(state)

SLOW_TICK_SECONDS = 2.0     # a pass of the loop that takes longer is printed, with what the loop was doing
IDLE_SECONDS = 3.0          # no combat decision for this long is printed too (once per stretch)

def play_until_over(manager : RunManager, client : WatchingClient, seconds : float = RUN_SECONDS) -> str:
    """Tick the manager until the game-over screen shows ("over"), the run stalls ("stalled") or takes too long ("timeout"). Slow passes and long
    stretches without a decision are printed (into the run's console.log) so a waiting loop can be found."""
    started = last_decision = time.time()
    decisions, idle_reported = manager.combat.decisions, False
    while True:
        tick_started = time.time()
        manager.tick()
        now = time.time()
        state = client.last
        if now - tick_started > SLOW_TICK_SECONDS:
            print(f"slow pass: {now - tick_started:.1f}s at {state.get('decision')} round {state.get('round')} kind {manager.combat.kind_of(state)}")
        if manager.combat.decisions != decisions:
            decisions, last_decision, idle_reported = manager.combat.decisions, now, False
        elif now - last_decision > IDLE_SECONDS and not idle_reported and state.get("decision") in ("combat_play", "hand_select"):
            idle_reported = True
            print(f"no decision for {now - last_decision:.1f}s at {state.get('decision')} round {state.get('round')} hand {len(state.get('hand') or [])} energy {state.get('energy')} "
                  f"kind {manager.combat.kind_of(state)} ended {manager.combat.ended} fight_floor {manager.combat.fight_floor}")
        if game_over(state):
            return "over"
        if now - client.changed_at > STALL_SECONDS:
            return "stalled"
        if now - started > seconds:
            return "timeout"

def count_lines(path : Path) -> int:
    return sum(1 for line in open(path, encoding="utf-8") if line.strip()) if path.exists() else 0

def difference_kinds(folder : Path) -> collections.Counter:
    """The differences a run logged, with the numbers taken out so the same kind of difference counts together."""
    import re
    kinds = collections.Counter()
    for name in ("mismatches.jsonl", "run_mismatches.jsonl"):
        path = folder / name
        if not path.exists():
            continue
        for line in open(path, encoding="utf-8"):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            for text in entry.get("differences") or [entry.get("message") or entry.get("kind") or "?"]:
                kinds[re.sub(r"-?\d+(\.\d+)?", "#", str(text))[:160]] += 1
    return kinds

def last_seen(client : WatchingClient, manager : RunManager) -> dict:
    player = client.last.get("player") or {}
    return {"act": manager.run_state.act, "floor": manager.run_state.floor, "hp": player.get("hp"), "max_hp": player.get("max_hp")}

def play_one(index : int, character : str, prefix : str, client : WatchingClient, states : bool, runs_dir : Path, agent_class=FastAgent, heal : bool = True) -> dict:
    name = f"{prefix}-{index:03d}-{character.lower()}-a{ASCENSION}"
    kwargs = run_paths(name, decisions=True, fights=True, states=states, runs_dir=runs_dir)
    folder = runs_dir / name
    result = {"run": name, "character": character, "started": datetime.now().isoformat(timespec="seconds")}
    real_stdout, sys.stdout = sys.stdout, Tee(sys.stdout, folder / "console.log")
    began = time.time()
    manager = None
    try:
        if not start_run(client, character):
            result["outcome"] = "start_failed"
            return result
        base = agent_class(out=folder / "agent.json", ascension=ASCENSION) if getattr(agent_class, "keeps_record", False) else agent_class()
        agent = LifeSaver(base, client) if heal else base
        manager = RunManager(agent, verify=True, client=client, **kwargs)
        result["heals"] = 0
        result["outcome"] = play_until_over(manager, client)
        if result["outcome"] == "over":
            manager.combat.leave(client.last)
            result["won"] = won(folder)
    except KeyboardInterrupt:
        result["outcome"] = "interrupted"
        raise
    except Exception:                       # noqa: BLE001  a crash in the agent or the sim is a finding, not the end of the batch
        result["outcome"] = "crashed"
        result["traceback"] = traceback.format_exc()
        (folder / "crash.txt").write_text(result["traceback"], encoding="utf-8")
    finally:
        sys.stdout.flush()
        sys.stdout = real_stdout
        result["seconds"] = round(time.time() - began)
        if manager is not None:
            result.update(last_seen(client, manager))
            result["heals"] = getattr(manager.agent, "heals", 0)
            result["steps_checked"], result["steps_mismatched"] = manager.combat.checked, manager.combat.mismatched
        result["mismatch_lines"] = count_lines(folder / "mismatches.jsonl")
        result["run_mismatch_lines"] = count_lines(folder / "run_mismatches.jsonl")
    return result

def main(argv : list[str] | None = None):
    global ASCENSION
    parser = argparse.ArgumentParser(prog="python -m agent_runner.auto", description=__doc__.split("\n\n")[0])
    parser.add_argument("--runs", type=int, default=10, help="how many runs to play (default 10)")
    parser.add_argument("--characters", default=",".join(CHARACTERS), help="comma-separated, cycled through (default: all five)")
    parser.add_argument("--prefix", default=None, help="name the run folders start with (default auto-<date>-<time>)")
    parser.add_argument("--full-agent", action="store_true", help="play with the full MCTS agent and its out-of-combat choosers (slow) instead of the fast agent: "
                        "a rollout policy in fights, random choices everywhere else")
    parser.add_argument("--agent", choices=("fast", "full", "selfplay"), default=None, help="fast (default), full (as --full-agent), or selfplay: the self-play suite's agent "
                        "(agents/selfplay/live.py: net card picks, walk shops and events, the net-guided MCTS)")
    parser.add_argument("--no-heal", action="store_true", help="do not heal (by default the console's heal is used when the agent is about to end a turn that would kill it, so runs go deep)")
    parser.add_argument("--no-instant", action="store_true", help="leave the game's animation speed alone (by default instant mode is switched on)")
    parser.add_argument("--restart-cycle", action="store_true", help="start the characters from the first again (by default a new batch carries on after the last character played, "
                        "remembered in auto-cycle.json)")
    parser.add_argument("--ascension", type=int, default=ASCENSION, help="the ascension to start runs at (default 0)")
    parser.add_argument("--states", action="store_true", help="also save states/ (the game state behind every decision: big)")
    args = parser.parse_args(argv)
    characters = [c.strip().upper() for c in args.characters.split(",") if c.strip()]
    unknown = [c for c in characters if c not in CHARACTERS]
    if unknown or not characters:
        parser.error(f"characters are {', '.join(CHARACTERS)}; got {args.characters!r}")
    agent_name = args.agent or ("full" if args.full_agent else "fast")
    if agent_name == "selfplay":
        from agents.selfplay.live import LiveSelfPlayAgent as agent_class
    else:
        agent_class = MyAgent if agent_name == "full" else FastAgent
    ASCENSION = args.ascension
    prefix = args.prefix or datetime.now().strftime("auto-%m%d-%H%M")
    client = WatchingClient()
    summary_path = RUNS / f"{prefix}-summary.jsonl"
    RUNS.mkdir(parents=True, exist_ok=True)
    kinds = collections.Counter()
    results = []

    if not args.no_instant:
        print("instant mode:", instant_mode(client))
    state = client.get_state()
    if on_menu(state) and state.get("can_continue_game"):          # a saved run (the game was closed mid-run): played out first, not abandoned
        print("a saved run is on the menu: continuing it")
        client.command("continue-game")
        if wait_until(client, lambda s: not on_menu(s), MENU_WAIT_SECONDS):
            state = client.get_state()
    if not on_menu(state) and not game_over(state):
        print("a run is in progress: the batch starts once it has ended (or is abandoned)")
        resumed = RUNS / f"{prefix}-resumed"
        resumed.mkdir(parents=True, exist_ok=True)
        base = agent_class(out=resumed / "agent.json", ascension=int((state.get("context") or {}).get("ascension") or 0)) if getattr(agent_class, "keeps_record", False) else agent_class()     # the agent of the batch plays it out, at the run's own ascension
        manager = RunManager(LifeSaver(base, client) if not args.no_heal else base, verify=True, client=client, log_path=str(resumed / "mismatches.jsonl"))
        try:
            print("resumed run:", play_until_over(manager, client))
        except Exception:               # noqa: BLE001  a crash in the run left over must not stop the batch
            import traceback
            traceback.print_exc()
            print("resumed run: crashed")
    if not on_menu(client.get_state()) and not return_to_menu(client):
        sys.exit("could not get back to the main menu")

    cycle_path = RUNS / "auto-cycle.json"
    played = 0
    if not args.restart_cycle:
        try:
            played = int(json.loads(cycle_path.read_text()).get("played", 0))
        except (OSError, ValueError, AttributeError):
            pass
    try:
        for i in range(1, args.runs + 1):
            character = characters[(played + i - 1) % len(characters)]
            cycle_path.write_text(json.dumps({"played": played + i}))
            print(f"=== run {i}/{args.runs}: {character} ===")
            result = play_one(i, character, prefix, client, args.states, RUNS, agent_class, not args.no_heal)
            results.append(result)
            kinds.update(difference_kinds(RUNS / result["run"]))
            with open(summary_path, "a", encoding="utf-8") as out:
                out.write(json.dumps(result) + "\n")
            print(f"=== {result['run']}: {result['outcome']}{' WON' if result.get('won') else ''} at act {result.get('act')} floor {result.get('floor')} hp {result.get('hp')}, "
                  f"{result['mismatch_lines']} combat + {result['run_mismatch_lines']} run differences ===")
            if result["outcome"] in ("start_failed", "stalled", "timeout", "crashed") or not on_menu(client.last):
                if not return_to_menu(client):
                    print("could not get back to the main menu: stopping the batch")
                    break
    except KeyboardInterrupt:
        print("\nstopped")
    print(f"\n{len(results)} run(s); outcomes: {dict(collections.Counter(r['outcome'] for r in results))}; summary in {summary_path}")
    print("most common differences:")
    for text, count in kinds.most_common(15):
        print(f"  {count:5d}  {text}")

if __name__ == "__main__":
    main()
