"""What drinking a potion now costs, in HP: the HP it would be worth at the act's boss, times the chance the slot it frees is not filled again before then.

Self-play boss fights (2026-11-24, boss fixed, entry HP, relics and upgrades held): each potion held going in lowers the log-odds of losing by 0.45-0.65,
the same as about 20 HP more going in (POTION_BOSS_HP), in all three acts. A potion drunk in a won elite saves about 5 HP. A potion is dropped by a fight
with chance about DROP_CHANCE; drunk now, it is lost to the boss only when fewer potions drop before the boss than the belt has room for after drinking it
(with the belt full, any drop would refill it). At an act's boss the potion goes on to the next act's boss (NEXT_ACT_FIGHTS fights to refill it); the last
fight of the run costs nothing (the search already drinks freely there)."""
from __future__ import annotations

import math

POTION_BOSS_HP = 20.0
DROP_CHANCE = 0.4
FIGHTS_PER_ROW = 0.5            # fights per map row still ahead (monsters, elites, the "?" rooms that turn into fights)
NEXT_ACT_FIGHTS = 8


def p_fewer(k : int, p : float, n : int) -> float:
    """P(Binomial(k, p) < n)."""
    return sum(math.comb(k, i) * p ** i * (1 - p) ** (k - i) for i in range(min(n, k + 1)))


def potion_price(held : int, slots : int, fights_left : float, final : bool = False) -> float:
    """The HP a potion line must save to be drunk, with `held` potions on a belt of `slots`, `fights_left` fights before the boss that matters."""
    if final or held <= 0:
        return 0.0
    room_after = max(1, slots - held + 1)
    return POTION_BOSS_HP * p_fewer(max(0, round(fights_left)), DROP_CHANCE, room_after)


def fights_before_boss(run, boss_fight : bool) -> float:
    """The fights left before the boss a potion kept now would serve: this act's (the rows still ahead), or, in a boss fight, the next act's."""
    if boss_fight:
        return NEXT_ACT_FIGHTS
    row = (getattr(run, "position", None) or (0, 0))[1]
    return FIGHTS_PER_ROW * max(0, run.map.rows - row)
