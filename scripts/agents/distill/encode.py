"""A fight state and its moves as numbers for the network distilled from the MCTS (agents/distill).

  encode_state(cs)          -> (indices, values): a sparse vector of STATE_DIM (most of it is zero)
  encode_action(cs, action) -> an int vector of ACTION_FIELDS: what the move is (kind, card, upgraded, target, potion, pile)

The state: the player (HP, block, energy, statuses), the cards by pile (a count per card id: hand, draw, discard, exhaust, and the upgraded ones in hand),
the relics and potions held, up to MAX_ENEMIES enemies (HP, block, intent, statuses, which enemy and which move: hashed, they are strings) and a pending pick.
Card, status, relic and potion ids are their enum's order (VOCAB is saved with a model, so a changed enum is noticed). Left out for now: card enchantments
and per-card changes (cost this turn, Rampage's bonus), the order of the known top of the draw pile, orbs and Osty."""
from __future__ import annotations

import math
import zlib

import numpy as np

from sts2_lite.card import CardId
from sts2_lite.potion import PotionId
from sts2_lite.relic import RelicId
from sts2_lite.status import StatusId

CARDS, STATUSES, RELICS, POTIONS = list(CardId), list(StatusId), list(RelicId), list(PotionId)
CARD_INDEX = {c: i for i, c in enumerate(CARDS)}
CARD_NAME_INDEX = {c.name: i for i, c in enumerate(CARDS)}
STATUS_INDEX = {s: i for i, s in enumerate(STATUSES)}
RELIC_INDEX = {r: i for i, r in enumerate(RELICS)}
POTION_INDEX = {p: i for i, p in enumerate(POTIONS)}
POTION_NAME_INDEX = {p.name: i for i, p in enumerate(POTIONS)}
VOCAB = {"cards": [c.name for c in CARDS], "statuses": [s.name for s in STATUSES], "relics": [r.name for r in RELICS], "potions": [p.name for p in POTIONS]}

MAX_ENEMIES = 5
ENEMY_HASH, MOVE_HASH, CHOICE_HASH = 256, 128, 32
PILES = ("hand", "discard", "draw", "offer")
ACTIONS = ("play_card", "end_turn", "use_potion", "choose_card", "confirm_choice")
ACTION_FIELDS = 6           # kind, card (0: none, else id + 1), upgraded, target (0: none, else slot + 1), potion (0: none, else id + 1), pile (0: none, else PILES + 1)

N_CARDS, N_STATUS = len(CARDS), len(STATUSES)
G_SCALARS = 24
ENEMY_SCALARS = 12
ENEMY_DIM = ENEMY_SCALARS + ENEMY_HASH + MOVE_HASH + N_STATUS

# offsets of the blocks of the state vector
O_SCALAR = 0
O_STATUS = O_SCALAR + G_SCALARS
O_HAND = O_STATUS + N_STATUS
O_HAND_UP = O_HAND + N_CARDS
O_DRAW = O_HAND_UP + N_CARDS
O_DISCARD = O_DRAW + N_CARDS
O_EXHAUST = O_DISCARD + N_CARDS
O_RELIC = O_EXHAUST + N_CARDS
O_POTION = O_RELIC + len(RELICS)
O_ENEMY = O_POTION + len(POTIONS)
O_CHOICE = O_ENEMY + MAX_ENEMIES * ENEMY_DIM
STATE_DIM = O_CHOICE + CHOICE_HASH + len(PILES) + 2


VALUE_CLIP = 50.0           # an enemy with placeholder HP in the millions would overflow the float16 the samples are kept in


def _hash(text, n : int) -> int:
    return zlib.crc32(str(text).encode()) % n

def _signed_log(x : float) -> float:
    return math.copysign(math.log1p(abs(x)), x)


class _Sparse:
    def __init__(self):
        self.v : dict[int, float] = {}

    def add(self, i : int, x : float):
        if x:
            self.v[i] = self.v.get(i, 0.0) + x

    def out(self) -> tuple[np.ndarray, np.ndarray]:
        keys = sorted(self.v)
        return np.array(keys, dtype=np.int32), np.clip(np.array([self.v[k] for k in keys], dtype=np.float32), -VALUE_CLIP, VALUE_CLIP)


def _statuses(s : _Sparse, base : int, status : dict):
    for sid, inst in status.items():
        i = STATUS_INDEX.get(sid)
        if i is not None:
            s.add(base + i, _signed_log(inst.amount) if inst.amount else 1.0)


def encode_state(cs) -> tuple[np.ndarray, np.ndarray]:
    p, s = cs.player, _Sparse()
    hp_scale = 80.0
    incoming = sum(e.attack_damage * max(1, e.num_attacks) for e in cs.enemies if e.current_hp > 0 and e.attack_damage)
    scalars = (p.current_hp / hp_scale, p.max_hp / hp_scale, p.current_hp / max(1, p.max_hp), p.block / 30.0, cs.energy / 3.0, cs.max_energy / 3.0,
               cs.turn_number / 10.0, len(p.hand) / 10.0, len(p.draw_pile) / 20.0, len(p.discard_pile) / 20.0, len(p.exhaust_pile) / 10.0,
               len(p.potions) / 3.0, float(cs.final_fight), incoming / 30.0, max(0, incoming - p.block) / max(1, p.current_hp),
               p.stars / 5.0, p.cards_played_total / 20.0, p.attacks_played_this_turn / 5.0, p.skills_played_this_turn / 5.0, len(cs.enemies) / 3.0,
               float(cs.pending_choice is not None), p.known_top / 5.0, len(p.orbs) / 3.0, float(p.osty is not None))
    for i, x in enumerate(scalars):
        s.add(O_SCALAR + i, float(x))
    _statuses(s, O_STATUS, p.status)
    for base, pile in ((O_HAND, p.hand), (O_DRAW, p.draw_pile), (O_DISCARD, p.discard_pile), (O_EXHAUST, p.exhaust_pile)):
        for c in pile:
            i = CARD_INDEX.get(c.card_id)
            if i is not None:
                s.add(base + i, 1.0)
                if base == O_HAND and c.is_upgraded:
                    s.add(O_HAND_UP + i, 1.0)
    for rid in p.relics:
        i = RELIC_INDEX.get(rid)
        if i is not None:
            s.add(O_RELIC + i, 1.0)
    for pot in p.potions:
        i = POTION_INDEX.get(pot.potion_id)
        if i is not None:
            s.add(O_POTION + i, 1.0)
    for k, e in enumerate(cs.enemies[:MAX_ENEMIES]):
        base = O_ENEMY + k * ENEMY_DIM
        alive = e.current_hp > 0
        hits = max(1, e.num_attacks) if e.attack_damage else 0
        for j, x in enumerate((1.0, float(alive), e.current_hp / 100.0, e.max_hp / 100.0, e.current_hp / max(1, e.max_hp), e.block / 30.0,
                               e.attack_damage / 20.0, hits / 3.0, e.attack_damage * hits / 30.0, float(e.is_minion), e.move_streak / 3.0, e.counter / 5.0)):
            s.add(base + j, float(x))
        s.add(base + ENEMY_SCALARS + _hash(e.enemy_id, ENEMY_HASH), 1.0)
        s.add(base + ENEMY_SCALARS + ENEMY_HASH + _hash(e.move_id, MOVE_HASH), 1.0)
        _statuses(s, base + ENEMY_SCALARS + ENEMY_HASH + MOVE_HASH, e.status)
    pc = cs.pending_choice
    if pc is not None:
        s.add(O_CHOICE + _hash(pc.kind, CHOICE_HASH), 1.0)
        if pc.pile in PILES:
            s.add(O_CHOICE + CHOICE_HASH + PILES.index(pc.pile), 1.0)
        s.add(O_CHOICE + CHOICE_HASH + len(PILES), float(pc.optional))
        s.add(O_CHOICE + CHOICE_HASH + len(PILES) + 1, pc.amount / 3.0)
    return s.out()


def encode_action(cs, action : dict) -> np.ndarray:
    kind = action.get("action")
    out = np.zeros(ACTION_FIELDS, dtype=np.int16)
    out[0] = ACTIONS.index(kind) if kind in ACTIONS else 0
    card = None
    if kind == "play_card":
        hand = cs.player.hand
        i = action.get("card_index", -1)
        if 0 <= i < len(hand):
            card = (CARD_INDEX.get(hand[i].card_id), hand[i].is_upgraded)
        out[3] = action.get("target", 0) + 1 if hand and 0 <= i < len(hand) and _targets(hand[i]) else 0
    elif kind == "choose_card":
        card = (CARD_NAME_INDEX.get(action.get("card_id")), bool(action.get("is_upgraded")))
        pile = action.get("pile")
        out[5] = PILES.index(pile) + 1 if pile in PILES else 0
    elif kind == "use_potion":
        out[4] = POTION_NAME_INDEX.get(action.get("potion_id"), -1) + 1
        out[3] = action["target"] + 1 if "target" in action else 0
    if card is not None and card[0] is not None:
        out[1], out[2] = card[0] + 1, int(card[1])
    out[3] = min(int(out[3]), MAX_ENEMIES)        # a sixth enemy and on share the last target slot
    return out


def _targets(card) -> bool:
    return getattr(card.target_type, "name", "") == "AnyEnemy"
