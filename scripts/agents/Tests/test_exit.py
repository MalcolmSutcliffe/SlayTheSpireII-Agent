"""Statistical confidence exit of the search. Run from scripts/."""
from __future__ import annotations
import math

import pytest

from agents.sts2_MCTS import MCTS as mcts_module
from agents.sts2_MCTS.MCTS import Z_SCORE, sts2_MCTS, sts2_DeterministicNode, backpropagate
from agents.sts2_MCTS.params import SearchConfig
from agents.Tests.test_mcts import make_state, strike
from agents.sts2_MCTS.params import DEFAULT_CONFIG

exit_check = getattr(sts2_MCTS, "_check_statistical_exit", None) or sts2_MCTS._check_statistacl_exit


def searcher(*children, sims=500):
    """A searcher whose root has children with the given (visits, mean reward, standard deviation)."""
    mcts = sts2_MCTS()
    mcts._search_config = SearchConfig()
    mcts._starting_hp = 80                  # the regret exit states its limit in HP, so it needs the fight's starting HP
    root = sts2_DeterministicNode(None, make_state([strike()]), None)
    for i, (visits, mean, std) in enumerate(children):
        child = sts2_DeterministicNode(root, make_state([strike()]), {"action": "play_card", "card_index": i, "target": 0})
        child.visits = visits
        child.total_reward = visits * mean
        child.total_reward_squared = (visits - 1) * std ** 2 + visits * mean ** 2     # sample variance == std ** 2
        root.children.append(child)
    mcts._root_node = root
    mcts._num_sims = sims
    return mcts


def test_nodes_start_with_no_squared_reward():
    assert sts2_DeterministicNode(None, make_state([]), None).total_reward_squared == 0.0

def test_backpropagate_adds_the_squared_reward_up_the_tree():
    root = sts2_DeterministicNode(None, make_state([]), None)
    child = sts2_DeterministicNode(root, make_state([]), None)
    backpropagate([root, child], 0.5)
    backpropagate([root, child], -1.0)
    for node in (root, child):
        assert node.total_reward == pytest.approx(-0.5)
        assert node.total_reward_squared == pytest.approx(1.25)
        assert node.visits == 2

def test_no_exit_before_the_minimum_sims():
    assert not exit_check(searcher((200, 0.9, 0.1), (100, 0.1, 0.1), sims=DEFAULT_CONFIG.min_sims - 1))

def test_no_exit_while_the_leader_has_few_visits():
    assert not exit_check(searcher((30, 0.9, 0.1), (20, 0.1, 0.1)))

def test_a_rival_given_up_on_far_behind_does_not_block_the_exit():
    assert exit_check(searcher((2000, 0.9, 0.2), (7, 0.3, 0.2), (1, 0.0, 0.0)))

def test_a_rival_with_few_visits_that_is_close_keeps_searching():
    assert not exit_check(searcher((200, 0.9, 0.3), (5, 0.8, 0.3)))
    assert not exit_check(searcher((200, 0.9, 0.1), (5, 0.1, 0.1), (0, 0.0, 0.0)))

def test_a_single_child_exits_at_once():
    assert exit_check(searcher((50, 0.5, 0.3)))

def test_a_clear_winner_exits():
    assert exit_check(searcher((300, 0.8, 0.3), (150, 0.2, 0.3)))

def test_a_noisy_near_tie_keeps_searching():
    assert not exit_check(searcher((120, 0.50, 0.5), (100, 0.48, 0.5)))

def test_practically_equal_moves_exit_at_the_indifference_limit():
    assert exit_check(searcher((200, 0.500, 0.001), (150, 0.500, 0.001)))

def test_a_forced_line_with_no_spread_exits():
    assert exit_check(searcher((100, 0.4, 0.0), (80, 0.4, 0.0)))

def test_the_standard_error_uses_variances_not_their_squares():
    """n = 100 each, standard deviation 0.3: SE = sqrt(2 * 0.09 / 100) = 0.0424, so Z * SE = 0.099 > 0.07."""
    assert 0.07 < Z_SCORE * math.sqrt(2 * 0.09 / 100)
    assert not exit_check(searcher((101, 0.57, 0.3), (100, 0.50, 0.3)))

def test_a_better_mean_on_a_less_visited_child_blocks_the_exit():
    """The move returned is the most visited one; if a rival looks better the search is not settled."""
    assert not exit_check(searcher((200, 0.4, 0.3), (100, 0.6, 0.3)))

def test_identical_rewards_do_not_break_the_variance():
    r = 1 / 3
    mcts = searcher((100, r, 0.0), (100, r, 0.0))
    for c in mcts._root_node.children:
        c.total_reward_squared = c.visits * r * r      # rounding can make Q - S^2 / n slightly negative
    assert exit_check(mcts) in (None, "BEST", "TIE")

def test_exit_thresholds_are_sane():
    assert Z_SCORE > 1.5 and 0 < DEFAULT_CONFIG.confidence.epsilon < 0.1


# ---------------------------------------------------------------- why the search stopped
def test_a_clear_winner_exits_as_best():
    assert exit_check(searcher((300, 0.8, 0.3), (150, 0.2, 0.3))) == "BEST"

def test_a_single_child_exits_as_one_child():
    assert exit_check(searcher((50, 0.5, 0.3))) == "ONE_CHILD"

def test_moves_that_are_equally_good_wins_exit_as_a_tie():
    """Both lines win (a win scores well above 0) and cannot be told apart: either is fine."""
    assert exit_check(searcher((100, 30.0, 0.0), (100, 30.0, 0.0))) == "TIE"

def test_moves_that_are_equally_lost_do_not_exit():
    """Both lines lose with the same score: that is not confidence, it is a search that has found nothing yet."""
    assert exit_check(searcher((100, -0.5, 0.0), (100, -0.5, 0.0))) is None
    assert exit_check(searcher((100, -0.5, 0.001), (100, -0.5, 0.001))) is None

def test_moves_that_barely_differ_in_a_loss_do_not_exit_as_a_tie():
    assert exit_check(searcher((100, -0.50, 0.01), (100, -0.51, 0.01))) != "TIE"

def children_visits(n, sims):
    """A root of n children, the first two clearly apart and well visited."""
    return searcher((60, 0.9, 0.1), (50, 0.1, 0.1), *[(40, 0.1, 0.1)] * (n - 2), sims=sims)

def test_more_moves_need_more_sims_before_the_search_may_exit():
    assert exit_check(children_visits(4, sims=200)) == "BEST"
    assert exit_check(children_visits(20, sims=700)) is None        # 20 moves: 40 sims each = 800
    assert exit_check(children_visits(20, sims=800)) == "BEST"

def test_few_moves_still_only_need_the_minimum_sims():
    assert exit_check(children_visits(2, sims=DEFAULT_CONFIG.min_sims)) == "BEST"


def _dying(kills, potion_wins=(0,)):
    m = searcher((100, -0.5, 0.1))
    m._search_config = SearchConfig()
    root = m._root_node
    root.children[0].action = {"action": "end_turn"}
    for i, w in enumerate(potion_wins):
        n = sts2_DeterministicNode(root, make_state([strike()]), {"action": "use_potion", "slot": i, "potion_id": "X", "target": 0})
        n.visits, n.wins, n.total_reward = 10, w, float(w)
        root.children.append(n)
    m._end_turn_kills = lambda move: kills
    return m

def test_an_end_turn_that_kills_drinks_the_potion_that_won_most():
    assert _dying(True, (1, 4, 2))._dying_drink({"action": "end_turn"})["slot"] == 1

def test_an_end_turn_that_survives_keeps_its_potions():
    assert _dying(False)._dying_drink({"action": "end_turn"}) is None

def test_no_potion_move_means_no_change():
    assert _dying(True, ())._dying_drink({"action": "end_turn"}) is None

def test_end_turn_kills_reads_the_sim():
    state = make_state([strike()])
    state.player.current_hp = 1
    state.enemies[0].move_id = next(iter(state.enemies[0].moves)) if getattr(state.enemies[0], "moves", None) else state.enemies[0].move_id
    m = searcher((100, -0.5, 0.1))
    m._root_node.state = state
    assert m._end_turn_kills({"action": "end_turn"}) in (True, False)      # runs the enemies' turn without error
