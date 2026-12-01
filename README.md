# Agent for Slay the Spire 2.

### DISCLAIMER : Claude Sonnet 5.5 and Opus 5.5 were used for writing sts2_lite (from decompiled sts2 code), Test suites, bug-fixing, and code refactoring.

## REFERENCES:

https://github.com/HKUDS/CLI-Anything/blob/main/skills/cli-anything-slay-the-spire-ii/SKILL.md -> Used for command line interface with STS2
    changes: 
    - added relic "status" field to state ouput
    - changed draw pile, discard pile, and exhaust pile to have full card information
    - expose various extra fields such as active, spent, cardsPlayedThisTurn, etc, for important relic functionality
    - reads and exposes the enemy move id, on top of the intent.

https://github.com/zhiyue/sts2-rl-agent -> headless sts2_env used for cross-referencing game behaviour

https://int8.io/monte-carlo-tree-search-beginners-guide/ -> used as reference for initial MCTS implementation

# Potential resources:

https://simthespire.wordpress.com/ -> Massive dataset of fights (expected damage, good cards to take, etc.. )



## Current functionality:

(In combat)

- Runs a monte-carlo-tree-search on card actions determining the best current action, using a sts2_lite simulator. 
- Uses deterministic and sampled non-deterministic nodes. 
- Various rollout policies
- Outcome score based on current HP for a win, prefering less turns. + large bonus for win (agent should always prefer win over loss)
- On a loss, the outcoume is scored based on how close the enemy was to dying.
- All enemy attack patterns modeled in engine.

(Out of combat) — `scripts/agents/deck_eval/`

Every out-of-combat choice is made by playing the candidates on the same simulated "walks" through the rest of the act (`route_sim.py`: the engine's
run simulator, fights played by the rollout policy, rewards / rest sites / shops / events as the engine does them) and comparing them walk by walk.

- Map: walks the candidate paths and keeps the best (`path_search.py`, ranked first by the node scores in `agents/pathing.py`).
- Card rewards: each card vs skipping (`card_reward_chooser.py`).
- Rest sites and upgrades (`upgrade_chooser.py`), shops (`shop_chooser.py`), events (`event_chooser.py`), ancients' relics (`ancient_chooser.py`).
- All tuning knobs (time budgets, thresholds, walk scoring) live in `DeckEvalConfig` (`config.py`): `MyAgent(deck_config=DeckEvalConfig().tuned(path_seconds=4))`,
  or `--deck path_seconds=4` on `python -m benchmarks.runs run`.
- The rollout policy's fights are corrected towards what the MCTS would get with a table fitted by `python -m benchmarks.policy_fit fit --write`
  (`policy_correction.json`).

## Running on PyPy

The engine and the MCTS are pure Python, and PyPy runs them about 2x faster with the same results. Use it for the long CPU-bound jobs:
self-play (`agents.selfplay.suite`, `label`, `evaluate`), paired fights (`agents.distill.pairs`), walks and the benchmarks.

    ~/path/to/pypy3.11/bin/pypy3 -m venv .venv-pypy && .venv-pypy/bin/pip install -r requirements-pypy.txt
    cd scripts && ../.venv-pypy/bin/python -m agents.selfplay.suite --out gen1 --runs 5000 --pilot mcts:100:big --workers 8 --batch 5

- **Same results.** The test suite gives the same results as CPython. Self-play logs and the recorded training data (`STS2_DISTILL_DIR`) are byte-identical.
  With the distilled net on, the chosen moves are the same, but searches can differ in the last bits: CPython 3.12+ `sum()` of floats is compensated and PyPy 3.11's is not.
- **Speed** (measured 2026-11-30):
  - The search alone: 2.2x faster, or 1.7x with the net.
  - Whole self-play runs (`mcts:100:big`): about 2x once warm.
- **Warm-up.** A fresh PyPy process runs at CPython speed for roughly its first 5 runs (about 2 minutes) while the JIT warms up; after 16 runs it is 1.4x ahead overall.
  - A job pays off when each worker plays dozens of runs or more.
  - For a short job, or `benchmarks.bench` (a fresh process per job, `maxtasksperchild=1`), CPython is as fast.
- **Memory.** A PyPy worker uses about 3x the memory of a CPython one (about 310 MB against 95 MB).
- **Training stays on CPython.** `agents.distill.train` and `accuracy` need torch, which has no PyPy build, so run them with `.venv`.
- **numpy** is held below 2.5 in `requirements-pypy.txt`: 2.5 has no PyPy 3.11 build.
- **Python version.** The code is written for 3.14. Every module starts with `from __future__ import annotations`, so it also runs on PyPy's 3.11. Keep that line in new files.

## known issues:

# TODO :

## sts_lite (slay the spire II headless imitator)

Card pools (multiplayer ignored)
 - [x] Colourless
 - [x] Curse
 - [X] Status
 - [X] Ancient
 - [x] Ironclad
 - [x] Silent
 - [ ] Necrobinder
 - [ ] Regent
 - [ ] Defect

Other features:
 - [x] In-combat relics
 - [x] Potions
 - [x] Enchantments
 

 ## MCTS :

 - [x] Rollout policies
 - [x] Enhanced rollout policies
 - [x] Time based max search rather than branch limit
 - [x] Optimize outcome scoring function
 - [x] Confidence exit (If the agent is confident enough in a move, finish the search)
 - [x] Transposition table
 - [x] Information preference (The agent should prioritize learning the outcome of random events e.g. draws, to perform subsequent moves with more information)
 - [x] Better outcome scoring 
 - [X] Concurrent search caching
 - [x] Identical move culling
 - [x] Benchmark harness. Create a fixed set of fights to play, use this to fine tune constants.
 - [x] Tied move paired RNG rollout decision (if two moves are tied at the end of search, use seeded rng to minimize noise between them)
 - [x] Check card order permuatations under stricter bounds to differentiate small differences in turn order
 - [x] Improve sim speed
 - [x] Root parallelization
 - [ ] Neural network rollout policy
 - [x] Seeded rollouts to reduce noise

 
 Waiting on engine:
 - [x] Potion use
 - [ ] end of act healing. Not strictly neccesarry. Most hp is still best

 ## Out of combat actions
 - [x] Map, card rewards, rest sites, shops, events, ancients (walk-based, see above)
 - [x] Value boss survival in the walk score: a walk that survives is credited with a share of the rooms still ahead (`continuation_share`, `act_rooms`), so a boss death forfeits them. The share is hand-set: calibrate it against real run outcomes.
 - [ ] Look further than one act (a learned run-value estimate at the end of a walk)
