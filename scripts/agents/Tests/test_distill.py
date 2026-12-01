from __future__ import annotations
import numpy as np
import pytest

from sts2_lite import rng
from agents.distill.encode import ACTION_FIELDS, ACTIONS, CARD_INDEX, O_HAND, STATE_DIM, encode_action, encode_state
from agents.distill.record import finish, load, sample, save
from agents.sts2_MCTS.MCTS import sts2_MCTS
from agents.sts2_MCTS.params import SearchConfig
from agents.Tests.test_mcts import defend, make_state, pommel, strike


def test_a_state_is_a_sparse_vector_with_the_hand_counted_by_card():
    cs = make_state([strike(), strike(), defend()])
    idx, val = encode_state(cs)
    assert len(idx) == len(set(idx)) and idx.max() < STATE_DIM and np.all(val != 0)
    hand = dict(zip(idx.tolist(), val.tolist()))
    assert hand[O_HAND + CARD_INDEX[strike().card_id]] == 2 and hand[O_HAND + CARD_INDEX[defend().card_id]] == 1


def test_a_move_names_its_kind_card_and_target():
    cs = make_state([pommel(), defend()])
    play = encode_action(cs, {"action": "play_card", "card_index": 0, "target": 0})
    assert play.shape == (ACTION_FIELDS,) and play[0] == ACTIONS.index("play_card") and play[1] == CARD_INDEX[pommel().card_id] + 1 and play[3] == 1
    assert encode_action(cs, {"action": "play_card", "card_index": 1, "target": 0})[3] == 0        # Defend has no target
    assert encode_action(cs, {"action": "end_turn"}).tolist() == [ACTIONS.index("end_turn"), 0, 0, 0, 0, 0]


def test_a_search_is_recorded_saved_and_loaded(tmp_path):
    cs = make_state([strike(), strike(), defend()], draw=[strike(), defend()])
    mcts = sts2_MCTS()
    rng.seed("distill")
    move, _ = mcts.monte_carlo_tree_search(cs, SearchConfig().tuned(max_sims=60, min_sims=60))
    s = [sample(cs, mcts, move), sample(cs, mcts, move)]
    finish(s, True, 41, "Elite", 2)
    save(s, tmp_path / "7.npz")
    save(s[:1], tmp_path / "8.npz")
    d = load(tmp_path)
    assert len(d["chosen"]) == 3 and d["run"].tolist() == [7, 7, 8]
    n = int(d["act_ptr"][1])
    assert n == len(mcts._root_node.children) and d["visits"][:n].sum() > 0 and 0 <= d["chosen"][0] < n
    assert d["state_ptr"][-1] == len(d["state_idx"]) and d["act_ptr"][-1] == len(d["actions"])
    assert d["final"][0].tolist() == [1.0, 41.0, 1.0, 2.0]


def test_the_numpy_net_matches_torch(tmp_path, monkeypatch):
    torch = pytest.importorskip("torch")
    import agents.distill.net as net
    monkeypatch.setattr(net, "MODELS", tmp_path)
    torch.manual_seed(1)
    model = net.torch_net(32, 16, 8)
    for p in model.parameters():
        torch.nn.init.normal_(p, std=0.3)
    cs = make_state([pommel(), strike(), defend()])
    idx, val = encode_state(cs)
    acts = np.stack([encode_action(cs, a) for a in ({"action": "play_card", "card_index": 0, "target": 0}, {"action": "play_card", "card_index": 2, "target": 0}, {"action": "end_turn"})])
    scale = np.array([50, 50, 60], np.float32)
    with torch.no_grad():
        value, logits = model(torch.tensor(idx, dtype=torch.long), torch.tensor(val), torch.tensor([0]), torch.tensor(net.scale_features(scale)),
                              torch.tensor(acts, dtype=torch.long), torch.zeros(len(acts), dtype=torch.long))
    net.export(model, "t", {})
    np_net = net.NumpyNet.load("t")
    h = np_net.embed(idx, val)
    p_win, q, hp = np_net.value(h, scale)
    assert abs(p_win - float(torch.sigmoid(value[0, 0]))) < 1e-4 and abs(q - float(value[0, 1])) < 1e-4
    assert np.allclose(np_net.policy(h, acts), torch.softmax(logits, 0).numpy(), atol=1e-5)


def test_a_search_with_the_net_sets_priors_and_tries_the_likeliest_move_first(tmp_path, monkeypatch):
    torch = pytest.importorskip("torch")
    import agents.distill.net as net
    import agents.sts2_MCTS.MCTS as M
    monkeypatch.setattr(net, "MODELS", tmp_path)
    monkeypatch.setattr(M, "_NETS", {})
    torch.manual_seed(2)
    model = net.torch_net(32, 16, 8)
    for p in model.parameters():
        torch.nn.init.normal_(p, std=0.5)
    net.export(model, "t", {})
    cs = make_state([pommel(), strike(), defend()], draw=[strike(), defend()])
    mcts = sts2_MCTS()
    rng.seed("net")
    config = SearchConfig().tuned(max_sims=40, min_sims=40, model="t", prior_weight=1.0, prior_order=True, value_mix=0.5)
    mcts._search_config = config
    mcts.monte_carlo_tree_search(cs, config)
    kids = mcts._root_node.children
    assert abs(sum(c.prior for c in kids) - 1.0) < 1e-5 and mcts._root_node.net_value is not None
    fresh = M.sts2_DeterministicNode(None, cs, None)
    M.expand_node(fresh)
    mcts._set_priors(fresh)
    assert mcts._unvisited_child(fresh) is max(fresh.children, key=lambda c: c.prior)


def test_the_net_gate_reads_the_fight_without_its_potions():
    """PotionParams.net_gate: the verdict is the net's forecast with the potions taken out, so the belt does not change it."""
    from sts2_lite.run.state import new_run
    from sts2_lite.campaign.combat import start_fight
    from sts2_lite.campaign.simulator import RunSimulator
    from sts2_lite.potion import Potion, PotionId
    from agents.sts2_MCTS.MCTS import sts2_MCTS
    from agents.selfplay.run import parse_pilot
    r = new_run(0, "IRONCLAD")
    r.act, r.act_id = 1, "OVERGROWTH"
    cs = start_fight(r, "BYGONE_EFFIGY_ELITE", "elite", RunSimulator(None, seed=1).game).combat_state
    m = sts2_MCTS()
    m._search_config = parse_pilot("mcts:10@n4,ng").search_config()
    m._starting_hp, m._starting_max_hp, m._expected_total_hp = cs.player.current_hp, cs.player.max_hp, 100.0
    bare = m._net_gate_verdict(cs, m._search_config.potions)
    cs.player.potions = [Potion(PotionId.VULNERABLE_POTION, 0), Potion(PotionId.SPEED_POTION, 1)]
    held = m._net_gate_verdict(cs, m._search_config.potions)
    assert held == bare and held["net"] and 0.0 <= held["p_win"] <= 1.0
    assert len(cs.player.potions) == 2


def _pair(cs_base, cs_alt, cost_base, cost_alt, run_seed):
    side = lambda cs, cost: {"idx": encode_state(cs)[0].tolist(), "val": encode_state(cs)[1].tolist(), "scale": [50.0, 50.0, 60.0], "cost": cost}
    return {"base": side(cs_base, cost_base), "alt": side(cs_alt, cost_alt), "run_seed": run_seed, "change": {"op": "add", "card": "X"}}


def test_paired_fights_teach_the_net_a_card_effect(tmp_path, monkeypatch):
    """The net starts with no idea what Pommel Strike does to a fight; fitted to pairs where adding it saves 20 HP, it learns the difference."""
    torch = pytest.importorskip("torch")
    import agents.distill.net as net
    from agents.distill.train import Pairs, evaluate_pairs, pair_losses
    monkeypatch.setattr(net, "MODELS", tmp_path)
    torch.manual_seed(0)
    model = net.torch_net(32, 16, 8)
    base, alt = make_state([strike(), defend()]), make_state([strike(), defend(), pommel()])
    pairs = Pairs([_pair(base, alt, 30.0, 10.0, 1 + k % 9) for k in range(8)] + [_pair(base, alt, 30.0, 10.0, 10)], "cpu")
    assert list(np.flatnonzero(pairs.held)) == [8]
    b = pairs.batch(np.arange(8))
    assert b["offsets"].shape == (16,) and b["cost"].tolist()[:2] == [30.0, 10.0]
    opt = torch.optim.Adam(model.parameters(), lr=1e-2)
    for _ in range(300):
        ls, _ = pair_losses(model, b)
        opt.zero_grad()
        (ls["pair"] + ls["pair_abs"]).backward()
        opt.step()
    ev = evaluate_pairs(model, pairs, np.array([8]))
    assert ev["delta_mae0"] == 20.0 and ev["delta_mae"] < 3.0
    net.export(model, "t", {})
    again = net.load_torch("t")
    assert all(torch.equal(again.state_dict()[k], v) for k, v in model.state_dict().items())


def test_pairs_design_is_repeatable_and_changes_one_card():
    from agents.distill.pairs import design
    states = [{"source": f"{s}/1/E", "encounter": "E", "kind": "Elite", "before": {"deck": ["STRIKE_IRONCLAD", "BASH"]}} for s in range(5)]
    a, b = design(states, 50, 3), design(states, 50, 3)
    assert a == b and {p["change"]["op"] for p in a} == {"add", "remove"}
    assert all(p["change"]["card"] in ("STRIKE_IRONCLAD", "BASH") for p in a if p["change"]["op"] == "remove")
