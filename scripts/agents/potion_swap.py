"""Potion swaps on a rewards screen with a full belt, priced by the distilled net for the deck at hand (live self-play agent).

A held potion is worth what the net says it saves in one fight (distill/shop_net.one_fight_saving: the better of this act's boss and its elites). For each
held potion p the swap "drop p, take the offered potion o" is priced as the cost with the belt as it is minus the cost with p replaced by o. p is thrown
away, or drunk when the game allows it outside a fight (Blood Potion, Ambergris: a heal), which adds the HP the heal gives back now. The best swap is made
when it gains more than MARGIN_HP.

Fruit Juice (+5 max HP, drunk at once: agents/potion_cycle.py) is something the net does not see: it always gets a slot, made by the cheapest swap.
The actions are the screen's potion actions (agent_runner/decision_builders.py); the reward to claim next is the potion the slot was made for."""
from __future__ import annotations

import numpy as np

from agents.decision import Decision, Option, potion_option
from agents.potion_cycle import held, potion_of
from sts2_lite.potion import PotionId

MARGIN_HP = 2.0
HEAL_SHARE = {PotionId.BLOOD_POTION: 0.20, PotionId.AMBERGRIS: 0.50}      # drinkable outside a fight (PotionUsage.AnyTime): their heal
ALWAYS_TAKE = (PotionId.FRUIT_JUICE,)


def heal_now(entry : dict, player : dict) -> float:
    """HP a held potion gives back if drunk here (0: it cannot be drunk outside a fight, or nothing is missing)."""
    share = HEAL_SHARE.get(potion_of(entry), 0.0)
    hp, max_hp = float(player.get("hp", player.get("current_hp", 0)) or 0), float(player.get("max_hp", 1) or 1)
    return min(share * max_hp, max(0.0, max_hp - hp))


def offered_potions(decision : Decision) -> list[dict]:
    return [it for it in decision.state.get("items") or [] if it.get("type") == "potion" and it.get("potion_id")]


class NetSwap:
    """`chooser`: a NetChooser (its costs()). choose(decision, snap) -> the potion action to take, or None; `wanted` is the potion a slot was just made for."""
    def __init__(self, chooser, margin : float = MARGIN_HP):
        self.chooser, self.margin, self.wanted = chooser, margin, None
        self.last : dict = {}               # the last priced swaps, for logs and tests

    def choose(self, decision : Decision, snap : dict) -> Option | None:
        player, belt, offered = decision.player, held(decision), offered_potions(decision)
        if player.get("open_potion_slots") != 0 or not belt or not offered:
            return None
        if any(r.get("id") == "SOZU" for r in player.get("relics") or [] if isinstance(r, dict)):
            return None
        ids = [str(p.get("id")) for p in belt]
        snap = dict(snap, potions=ids)
        variants, keys = [], []
        for o in offered:
            for i in range(len(belt)):
                variants.append(dict(snap, potions=ids[:i] + ids[i + 1:] + [str(o["potion_id"])]))
                keys.append((o, belt[i]))
        from agents.distill.shop_net import one_fight_saving
        c, targets = self.chooser.costs(snap, variants)
        gains = one_fight_saving(c[:, :1] - c[:, 1:], targets) if len(targets) else np.zeros(len(variants))
        gains = gains + np.array([heal_now(p, player) for _, p in keys])
        self.last = {(str(o["potion_id"]), str(p.get("id"))): round(float(g), 2) for (o, p), g in zip(keys, gains)}
        forced = [j for j, (o, _) in enumerate(keys) if potion_of(o) in ALWAYS_TAKE]
        j = max(forced or range(len(keys)), key=lambda k: gains[k])
        if not forced and gains[j] <= self.margin:
            return None
        o, p = keys[j]
        self.wanted = str(o["potion_id"])
        drink = potion_option("use", p)
        if heal_now(p, player) > 0 and any(x.action == drink.action for x in decision.options):
            return drink
        return potion_option("discard", p)

    def claim(self, decision : Decision) -> Option | None:
        """The claim of the potion a slot was made for, when the screen offers it."""
        if self.wanted is None:
            return None
        hit = next((o for o in decision.options_named("claim_reward") if str((o.data or {}).get("potion_id")) == self.wanted), None)
        if hit is not None or not offered_potions(decision):
            self.wanted = None
        return hit
