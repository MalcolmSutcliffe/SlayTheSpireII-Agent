"""A card chooser on the distilled net: take the card that most lowers the forecast cost of the run's big fights, this act's and the later acts' bosses.

  make_chooser("net:n3[:FUTURE[:MARGIN]]")

For a reward screen each option (each card, and skipping) is the deck the run would have; the net forecasts (preview.preview: turn 1 of the fight set up
from the snapshot, aligned shuffles, the value heads averaged) the cost of
    this act's boss (weight 1), this act's elites (weight 1, shared), and each later act's boss pool (weight FUTURE each, shared within the pool),
the later fights at full HP (an act starts healed) in that act. cost = P(lose) * HP + (1 - P(lose)) * HP lost if won for this act's fights; for the later
acts' bosses HP_PER_LOGIT * logit P(lose) instead: an act 1 deck loses to an act 3 boss ~99% of the time, where the HP cost saturates and no card moves it. A card's score is the weighted
cost the deck without it has minus with it (HP saved); skipping scores MARGIN. All options of a fight share its shuffle seeds, so their difference
is the card's, not the draw's. Only differences are used: an act 1 deck against an act 3 boss is out of what the net saw, its level is off.

Runs die mostly to the act 3 bosses (QUEEN, TEST_SUBJECT), which an act-only score never sees; FUTURE is how much the picks look ahead."""
from __future__ import annotations

import functools

import numpy as np

from agents.distill.net import NumpyNet
from agents.distill.path_net import act_of_boss
from agents.distill.preview import preview
from agents.selfplay.choosers import card_key

SHUFFLES = 4
HP_PER_LOGIT = 10.0                       # d cost / d logit P(lose) at P = 0.5 for a fight that takes ~40 of 80 HP when won
P_CLIP = 1e-4
LATER = {2: "HIVE", 3: "GLORY"}          # the act 2 and act 3 of every run (act 1: OVERGROWTH or UNDERDOCKS)


@functools.lru_cache(maxsize=4)
def _net(name : str) -> NumpyNet:
    return NumpyNet.load(name)


def _logit(p : float) -> float:
    p = min(max(p, P_CLIP), 1 - P_CLIP)
    return float(np.log(p / (1 - p)))


class NetChooser:
    def __init__(self, model : str = "n4", future : float = 1.0, margin : float = 0.0, shuffles : int = SHUFFLES):
        self.net, self.future, self.margin, self.shuffles = _net(model), future, margin, shuffles

    def targets(self, snap : dict) -> list[tuple[dict, str, str, float]]:
        """(snapshot to fight from, encounter, room kind, weight, later act)."""
        from sts2_lite.encounters.acts import ACTS
        act, boss, out = int(snap.get("act") or 1), snap.get("boss"), []
        act_obj = act_of_boss(boss)
        if boss:
            out.append((snap, boss, "Boss", 1.0, False))
        if act_obj is not None and act_obj.elites:
            out += [(snap, e.id, "Elite", 1.0 / len(act_obj.elites), False) for e in act_obj.elites]
        if self.future > 0:
            for a in range(act + 1, 4):
                bosses = ACTS[LATER[a]].bosses
                later = dict(snap, act=a, hp=snap["max_hp"], boss=None)
                out += [(later, b.id, "Boss", self.future / len(bosses), True) for b in bosses]
        return out

    def costs(self, snap : dict, variants : list[dict]) -> tuple[np.ndarray, list]:
        """The cost of each target fight (rows) for snap and each variant (columns, snap first): a variant is the snapshot with a different deck, relics or
        potions. Fights the engine could not set up for some column are dropped (with their targets)."""
        targets = self.targets(snap)
        base = [snap] + variants
        c = np.zeros((len(targets), len(base)))
        for i, (s, enc, kind, _, later) in enumerate(targets):
            for j, v in enumerate(base):
                try:
                    f = preview(self.net, dict(s, relics=v["relics"], potions=v["potions"]), enc, kind, deck=list(v["deck"]), shuffles=self.shuffles, seed=1000 * i)
                    c[i, j] = HP_PER_LOGIT * _logit(f["p_lose"]) if later else f["cost"]
                except Exception:
                    c[i, j] = np.nan
        ok = ~np.isnan(c).any(axis=1) if len(targets) else np.zeros(0, bool)
        return c[ok], [t for t, k in zip(targets, ok) if k]

    def savings(self, snap : dict, decks : list[list[str]]) -> np.ndarray:
        """HP saved over the weighted fights by each of `decks` against snap's own deck; positive helps."""
        c, targets = self.costs(snap, [dict(snap, deck=d) for d in decks])
        if not targets:
            return np.zeros(len(decks))
        w = np.array([t[3] for t in targets])
        return -(w @ (c[:, 1:] - c[:, :1]))

    def removal_savings(self, snap : dict, keys : list[str]) -> np.ndarray:
        """HP saved by removing one copy of each card."""
        def without(k):
            d = list(snap["deck"])
            d.remove(k)
            return d
        return self.savings(snap, [without(k) for k in keys])

    def scores(self, snap, offered):
        keys = [card_key(c) for c in offered]
        return [float(x) for x in self.savings(snap, [list(snap["deck"]) + [k] for k in keys])] + [self.margin]

    def upgrade_savings(self, snap : dict, keys : list[str]) -> np.ndarray:
        """As StrengthChooser's: one copy of each card upgraded. The net sees upgrades only in the hand, so this is weak until the encoding marks them in every pile."""
        def upgraded(key):
            deck = list(snap["deck"])
            if key in deck:
                deck[deck.index(key)] = key + "+"
            return deck
        return self.savings(snap, [upgraded(k) for k in keys])
