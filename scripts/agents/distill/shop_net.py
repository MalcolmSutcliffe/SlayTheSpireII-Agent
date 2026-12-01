"""Shopping on the distilled net: every stocked item, relic, card, potion or a card removal, is judged the same way, by what the net says it saves.

  path extra "+netshop" (selfplay/run.py), with a net chooser (--chooser net:MODEL[:FUTURE])

Each purchase is a change to the run the net can see (a card added, a relic or a potion held, a card gone); its saving S is NetChooser's: the HP the
weighted fights (this act's boss and elites, the later acts' bosses) cost less after it. A potion is drunk once, so it counts for one fight: the better
of this act's boss and an elite of this act (its pool's mean). The removal is of the card whose going saves the most.

Gold left is worth something only where it can be spent later: rate HP per gold while a shop is still reachable (the act's map from here, or a later
act), 0 when this is the last shop of the run. One purchase per screen (the shop comes back with the new gold): the item with the most
    S - rate * price
if that is above 0, else leave. Nothing ranks relics over cards or potions: the net's S does. The net does not see effects outside fights
(max HP, gold, rest-site relics): those relics are judged by their fights alone.

One rule by hand: Membership Card (every later price halved, which no fight shows) is bought first whenever the gold is at least twice its price.

Each purchase is logged in the run's `shops` (scores, price, chosen)."""
from __future__ import annotations

import numpy as np

from agents.selfplay.choosers import card_key

import os

GOLD_RATE = float(os.environ.get("STS2_GOLD_RATE", 0.03))    # HP per gold while a shop is still ahead: a 100 g buy must save 3 HP. Buys save ~5-17 HP for 50-170 g;
                                                            # at 0.1 a run left an act 3 shop with 467 g and died holding it


def shop_ahead(planner, act : int) -> bool:
    """A shop can still be reached: a later act, or a shop node reachable on this act's map from the node the planner last chose."""
    if act < 3:
        return True
    at = getattr(planner, "at", None)
    if not at:
        return False
    from agents.route import node_kind
    search, here = at[0], at[1]
    nodes, seen = search.nodes, set()
    todo = [tuple(c) for c in ((nodes.get(here) or {}).get("children") or [])]
    while todo:
        c = todo.pop()
        if c in seen:
            continue
        seen.add(c)
        n = nodes.get(c) or {}
        if node_kind(n.get("type")) == "shop":
            return True
        todo += [tuple(x) for x in n.get("children") or []]
    return False


def removable(deck_cards : list[dict]) -> list[str]:
    """The distinct card keys a removal could take."""
    return sorted({card_key(c) for c in deck_cards if c.get("removable", True) is not False and c.get("id")})


class NetShopper:
    def __init__(self, chooser, rate : float = GOLD_RATE):
        self.chooser, self.rate, self.ranked = chooser, rate, []

    def variants(self, snap : dict, items : list[dict], deck_cards : list[dict], open_slots : int) -> list[tuple[dict, dict, str]]:
        """(item, the snapshot after buying it, what it is), for each affordable item (the removal: one per removable card)."""
        out = []
        for it in items:
            if not it.get("can_afford"):
                continue
            cat = it.get("category")
            if cat == "card" and it.get("card_id"):
                out.append((it, dict(snap, deck=snap["deck"] + [str(it["card_id"])]), str(it["card_id"])))
            elif cat == "relic" and it.get("relic_id"):
                out.append((it, dict(snap, relics=snap["relics"] + [str(it["relic_id"])]), str(it["relic_id"])))
            elif cat == "potion" and it.get("potion_id") and open_slots > 0:
                out.append((it, dict(snap, potions=snap["potions"] + [str(it["potion_id"])]), str(it["potion_id"])))
            elif cat == "card_removal":
                for k in removable(deck_cards):
                    d = list(snap["deck"])
                    d.remove(k)
                    out.append((it, dict(snap, deck=d), "-" + k))
        return out

    def choose(self, snap : dict, items : list[dict], deck_cards : list[dict], open_slots : int, last_shop : bool) -> tuple[dict | None, str | None, dict]:
        """(the item to buy or None to leave, the card to remove when it is the removal, the log record)."""
        vs = self.variants(snap, items, deck_cards, open_slots)
        rate = 0.0 if last_shop else self.rate
        record = {"act": snap["act"], "floor": snap["floor"], "gold": snap.get("gold", 0), "rate": rate, "options": [], "chosen": None}
        card = next((it for it in items if it.get("can_afford") and it.get("relic_id") == "MEMBERSHIP_CARD"), None)
        if card is not None and snap.get("gold", 0) >= 2 * card.get("cost", 0):
            record["chosen"] = "MEMBERSHIP_CARD"
            return card, None, record
        self.ranked = []
        if not vs:
            return None, None, record
        c, targets = self.chooser.costs(snap, [v[1] for v in vs])
        saved = c[:, :1] - c[:, 1:]                             # per fight, HP saved by each variant
        w = np.array([t[3] for t in targets])
        s = w @ saved
        is_potion = [v[0].get("category") == "potion" for v in vs]
        if any(is_potion):
            once = one_fight_saving(saved, targets)
            for j, p in enumerate(is_potion):
                if p:
                    s[j] = once[j]
        net = s - rate * np.array([float(v[0].get("cost", 0)) for v in vs])
        record["options"] = [[v[2], int(v[0].get("cost", 0)), round(float(x), 2)] for v, x in zip(vs, s)]
        self.ranked = sorted([(float(x), v[0], v[2]) for x, v in zip(net, vs)], key=lambda t: -t[0])
        j = int(np.argmax(net))
        if net[j] <= 0:
            return None, None, record
        record["chosen"] = vs[j][2]
        it, what = vs[j][0], vs[j][2]
        return it, (what[1:] if what.startswith("-") else None), record


def t_kind(target) -> str:
    return target[2]


def one_fight_saving(saved : np.ndarray, targets : list) -> np.ndarray:
    """Per variant (column of `saved`, HP saved per target fight): a potion's saving, drunk once: the better of this act's boss and its elites (each a mean)."""
    now = [i for i, t in enumerate(targets) if not t[4]]
    groups = [g for g in ([i for i in now if t_kind(targets[i]) == "Boss"], [i for i in now if t_kind(targets[i]) == "Elite"]) if g]
    if not groups:
        return np.zeros(saved.shape[1])
    return np.max([saved[g].mean(axis=0) for g in groups], axis=0)


WALK_TOP = 4             # +walkshop: the items the fast score ranks highest that the walks judge (with leaving)
WALKS = 48


def opening(item : dict, what : str):
    """The purchase as a change to a walk's run (distill/walks.py): the price paid, then the engine's own effect."""
    from agents.selfplay.choosers import card_key as key_of
    from agents.strategy.experiments import deck_entry
    from sts2_lite.relic import run_hooks
    price, cat = int(item.get("cost", 0)), item.get("category")

    def apply(sim):
        r = sim.run_state
        r.gold = max(0, r.gold - price)
        if cat == "card":
            run_hooks.add_to_deck(r, deck_entry(what))
        elif cat == "relic":
            sim.gain_relic(what)
        elif cat == "potion":
            sim.add_potion(what)
        elif cat == "card_removal":
            k = what[1:]
            i = next((i for i, c in enumerate(r.deck) if key_of(c) == k), None)
            if i is not None:
                r.deck.pop(i)
    return apply


def walk_choice(walker, ranked : list) -> tuple[int | None, list]:
    """Of leaving (None) and the top WALK_TOP of `ranked` ((fast score, item, what)), the one with the most fights won ahead on the walks:
    (index into ranked or None, [[what, mean gain, se]])."""
    top = ranked[:WALK_TOP]
    if not top:
        return None, []
    v = walker.values([None] + [opening(it, what) for _, it, what in top])[:, :, 2]
    d = v[:, 1:] - v[:, :1]
    m, se = d.mean(axis=0), d.std(axis=0, ddof=1) / np.sqrt(len(v))
    j = int(np.argmax(m))
    return (j if m[j] > 0 else None), [[t[2], round(float(a), 3), round(float(b), 3)] for t, a, b in zip(top, m, se)]
