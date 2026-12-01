"""Everything that tunes the search, in one place.

`SearchConfig` is what a search is given. Besides its own fields it holds five groups of numbers, each a frozen dataclass:
  reward      how a finished rollout is scored            (RewardParams)
  uct         the exploration term and the information bonus (UctParams)
  confidence  when the search may stop and when moves count as tied (ConfidenceParams)
  potions     when the search may drink a potion          (PotionParams)
  heuristic   how the rollout policies weigh cards         (HeuristicParams)
Nothing here is changed at runtime: to try another value make another config, e.g. `SearchConfig().tuned(p_random_action=0.0)`
(`tuned` takes the name of any field of the config or of its groups). The sweeps and tests do this instead of patching modules.
Rollout policy functions take a HeuristicParams; asked for none they use `DEFAULT_HEURISTIC`."""
from __future__ import annotations
import dataclasses
from dataclasses import dataclass, field
from enum import Enum, auto

from sts2_lite.card import CardRarity
from sts2_lite.potion import PotionId


class RolloutPolicy(Enum):
    FirstAction = auto()            # just play first action (works surprisingly well)
    RandomAction = auto()           # random choice from all abailable actions
    RandomPlayble = auto()          # random choice that prefers playable cards first, then end turn
    RandomPlayblePEndTurn = auto()  # random playable, with p_end_turn

    # Bias towards playing higher rarity cards first.
    # Prefer block when being attacked.
    # Exceptions for certain cards that perform better when played later (i.e. body slam)
    RarityPreference = auto()

    # Situation-aware weighted choice (Powers and draw first, Vulnerable before attacks, block only while damage is unblocked)
    ClaudeHeuristic = auto()

    # ClaudeHeuristic with the dice taken out: always plays the highest-weighted card (ties go to the first in hand), never rolls the random
    # action. The same position plays out the same way every rollout, so moves are compared on the draws and not on the policy's luck.
    ClaudeHeuristicGreedy = auto()

    # The walk's own policy (deck_eval): cards weighed by what a play does (the damage, block, draw ... measured on the engine, card_profile.json) for the energy it
    # costs, so the energy goes where it does the most. The MCTS's rollouts keep ClaudeHeuristic.
    WalkHeuristic = auto()

    # The walk's other policy: plans the whole turn (the set of cards in the hand, within the energy, that does the most: damage, kills, block that stops damage,
    # Vulnerable before attacks ...), plays its first card, and plans again.
    WalkPlanner = auto()


@dataclass(frozen=True)
class RewardParams:
    """How a finished rollout is rated (MCTS._rate_outcome): a win is win_base + the HP kept (as a share of the starting HP), a loss is
    minus the share of the enemies' HP still left."""
    win_base : float = 20.0
    hp_weight : float = 1.0                 # the weight of the HP a won fight ends with; 0 for a fight followed by a full heal (an act 1-2 boss at A0), where only winning counts
    turn_cost : float = 0.1                 # a win loses this much HP of score per turn it took
    loss_turn_bonus : float = 0.02          # a loss gains this much (a share of the enemies' HP) per turn lasted: dying later leaves more chances to find a win
    max_hp_scaling : float = 2.0
    gold_per_hp : float = 10.0              # gold that is worth one HP: the gold a won fight ends with (Hand of Greed, the Royalties reward, gold a Fat Gremlin carries back) counts for 1/this in HP, the gold lost (stolen by a Gremlin Merc, spent by Seal of Gold) minus it; 0 or less ignores gold
    stolen_card_hp : float = 10.0           # HP a card still held by a Thieving Hopper at the end of a won fight is worth (it escaped with it): killing the Hopper gives the card back
    card_removal_hp : float = 10.0          # HP a card removal is worth: each stack of Forbidden Grimoire gives one when the fight is won
    card_upgrade_hp : float = 6.0           # HP an upgrade of a random deck card is worth: each stack of Improvement (Mad Science) gives one when the fight is won
    card_reward_hp : float = 6.0            # HP an extra card reward is worth: each kill with The Hunt adds one
    scythe_growth_hp : float = 4.0          # HP each play of The Scythe from the deck is worth: its deck version keeps the +5 damage
    genetic_algorithm_growth_hp : float = 4.0   # HP each play of Genetic Algorithm from the deck is worth: its deck version keeps the +3 block
    goopy_growth_hp : float = 1.0           # HP each play of a Goopy card from the deck is worth: its deck version keeps the +1 block
    lizard_tail_share : float = 0.5          # a Lizard Tail still unused at the end of a won fight counts this share of the max HP as HP (what it would revive the player with), so the search does not die to spend it
    loss_potion_bonus : float = 0.0         # a line that is not won and has the player alive gains this for each potion held (set from PotionParams.kept_potion_loss_bonus when gated)
    default_potion_bonus : int = 16         # the potion prices below apply only when PotionParams.gated is off
    potion_bonus : dict[PotionId, int] = field(default_factory=lambda: {
        PotionId.BLOOD_POTION : 18,
        PotionId.FORTIFIER : 15,
        PotionId.HEART_OF_IRON : 18,
        PotionId.SWIFT_POTION : 12,
        PotionId.FRUIT_JUICE : 16,
        PotionId.LUCKY_TONIC : 18,
        PotionId.OROBIC_ACID : 20,
        PotionId.SHACKLING_POTION : 18,
        PotionId.SHIP_IN_A_BOTTLE : 20,
        PotionId.GIGANTIFICATION_POTION : 20,
        PotionId.SOLDIERS_STEW : 15,
        PotionId.AMBERGRIS : 45,
        PotionId.POTION_SHAPED_ROCK : 2,
    })


@dataclass(frozen=True)
class UctParams:
    """The exploration term is sized by the spread of the rewards the search has seen (the lowest to the highest rollout): half that spread,
    to the exploration_power. Before any win it is a fraction of a point (losses are -1..0), so the search can tell moves apart by their
    enemy HP; once a win has been found it is ~21 points wide and the scale is what a fixed one of that size gave. Fully scaling made the
    search over-explore on short budgets, none made it miss rare wins (tested on whole fights)."""
    exploration_power : float = 0.75
    min_reward_span : float = 0.2           # the span is never taken smaller than this (the first rollouts have seen almost nothing)
    exploration_scale : float | None = None # a number fixes the scale (the benchmark's reference searches set one); None sizes it from the rewards seen
    # information bonus: see sts2_MCTS._information_value
    info_sigma : float = 0.05               # spread of the outcomes' values (reward units) at which a chance node earns 76% of the largest bonus (tanh(1))
    info_min_visits : int = 2               # a sampled outcome's value counts once it has been visited this often


@dataclass(frozen=True)
class NetParams:
    """The network distilled from the search (agents/distill) guiding it. Off unless `model` names one (data/distill/models/NAME).
    prior_weight: a move's UCT score gains prior_weight * (the exploration scale) * P(move) / (1 + its visits), P the net's policy over the node's moves;
    prior_order: a node's unvisited moves are tried in the order of P (else the order the engine lists them);
    value_mix: a leaf's rollout result r counts as (1 - value_mix) * r + value_mix * (the net's estimate of the search's mean reward there)."""
    model : str | None = None
    prior_weight : float = 0.0
    prior_order : bool = False
    value_mix : float = 0.0


@dataclass(frozen=True)
class ConfidenceParams:
    """When the search may stop on its own (MCTS._check_statistical_exit) and when the top moves count as tied (MCTS._pick_root_child)."""
    epsilon : float = 0.005
    max_regret_hp : float = 1.0             # stop when picking the most visited move is expected to cost no more than this many HP against the other moves, whatever the sampling noise (0 = off; 1.0 chosen by benchmarking 22 captured fights, see the regret table); see MCTS._expected_regret
    regret_min_visits : int = 150           # ... but not before the most visited move has this many visits: a rare loss that no rollout has met yet would make the estimates look surer than they are
    tie_min_visits : int = 30               # the top move needs this many visits before a tie is considered
    tie_visit_fraction : float = 0.5        # a tied move needs this share of the top move's visits: a thin estimate is within the margin by luck
    dominance_share : float = 0.95          # stop when the most visited move has this share of the root's visits (0 = off): the tree has given up on the rest, and a rival
    dominance_min_visits : int = 300        # ... with a handful of visits never gets enough to be ruled out by the tests above (the search ran to its limit); not before this many visits


@dataclass(frozen=True)
class PotionParams:
    """When the search may drink a potion (MCTS.monte_carlo_tree_search).

    With `gated`, a search first runs without any potion move. When the best line of that search looks bad enough (it wins less often
    than `win_threshold`, or it is expected to cost more than `hp_loss_fraction` of the max HP over the fight), the search is run again
    with the potions allowed at every turn of the tree, and they stay allowed until one has been drunk; then the gate closes again.
    Potions are then not priced in HP: a kept one is worth only `kept_potion_bonus` (so equal lines still keep it), and
    RewardParams.potion_bonus / default_potion_bonus are not used. Without `gated` every search may drink and those prices apply."""
    gated : bool = True
    win_threshold : float = 0.9             # the gate opens when the best line wins less often than this ...
    hp_loss_fraction : float = 0.35         # ... or is expected to lose more than this share of the max HP in the fight (a loss counts as losing all the HP the fight started with)
    kept_potion_bonus : float = 0.5         # HP a won fight is worth more for each potion still held (gated search only): a tie-break, not a price
    kept_potion_loss_bonus : float = 0.02   # reward an unfinished or lost line (player still alive) gains for each potion still held (gated search only), so holding is not worth nothing when the line looks bad
    rollout_use : bool = True               # while potions are allowed, the rollouts drink one when the turn would otherwise end with this much danger (below), so "hold it" lines are credited with a later use
    rollout_danger : float = 0.3            # ... the damage still to come through the block, as a share of the current HP
    drink_when_dying : bool = True          # the pick is to end the turn and every rollout through it is lost: a held potion is drunk instead
    potion_z : float = 2.0                  # a potion move is only played when the paired check finds it ahead of every non-potion line by this many standard errors ...
    potion_min_gain_hp : float = 2.0        # ... and by at least this many HP (a share of the starting HP in reward units)
    net_gate : bool = False                 # the gate reads the fight from the distilled net (NetParams.model) instead of the first search: its P(win) and HP at the end
                                            # for this state with the potions taken out (the net learned fights in which the potions were drunk). A 100-sim first search
                                            # read a full-HP act 1 elite as 38% to win (the net: 98%) and the agent drank its whole belt there


@dataclass(frozen=True)
class HeuristicParams:
    """The numbers of the rollout policies (the functions are in MCTS.py)."""
    p_end_turn : float = 0.02               # RandomPlayblePEndTurn: chance to end the turn instead of playing a card
    rarity_weights : dict[CardRarity, float] = field(default_factory=lambda: {
        CardRarity.Ancient : 4,         # Note: usually ancient cards are very good. Right now we only have neow's fury, which is about an uncommn.
        CardRarity.Rare : 8,
        CardRarity.Uncommon : 4,
        CardRarity.Token : 4,           # Note : Token and event cards seem to be about the same as uncommon, in terms of strength.
        CardRarity.Event : 4,
        CardRarity.Common : 2,
        CardRarity.Basic : 1,           # baseline: a basic card is value 1. Model other weights around that value
        CardRarity.Status : 0.1,        # only playable status is slimed
        CardRarity.Curse : 0.01,
    })
    p_random_action : float = 0.05          # chance a heuristic rollout plays a uniformly random action (end_turn included)
    block_mult : float = 24.0               # a block card's weight grows to (1 + block_mult)x as the unblocked incoming damage reaches block_cap
    block_cap : int = 15
    draw_first : float = 4.0                # draw / energy cards
    no_room : float = 0.1                   # ... when the hand has no room for what they draw
    draw_room : int = 3                     # needs len(hand) <= MAX_HAND_SIZE - draw_room
    vuln_first : float = 4.0                # a card that applies Vulnerable, while some enemy lacks it
    attack_before_vuln : float = 0.1        # an attack on a non-vulnerable target while a Vulnerable card can be played
    power_first : float = 3.0               # Heuristic policy only
    upgrade_weight : float = 1.5            # Heuristic policy only: an upgraded card is worth about half as much again (Strike 6 -> 9), and was likely upgraded because the deck wants it played
    # WalkHeuristic only: the worth of what a play does, in points of damage (a card's score is its worth for the energy it costs: worth / max(cost, 0.5) ** walk_cost_power)
    walk_block_value : float = 0.8          # a point of block that stops damage still coming (block beyond that is worth walk_spare_block per point)
    walk_spare_block : float = 0.1
    walk_draw_value : float = 4.0           # a card drawn
    walk_energy_value : float = 5.0         # a point of energy gained
    walk_vuln_value : float = 6.0           # putting Vulnerable on a target that has none
    walk_weak_value : float = 3.0
    walk_strength_value : float = 8.0       # a point of Strength
    walk_power_value : float = 10.0         # a Power (its own Strength, if any, is counted on top)
    walk_hp_cost : float = 1.5              # a point of HP the card costs
    walk_cost_power : float = 1.0           # 0: the energy a card costs does not matter, 1: its worth per energy
    walk_kill_value : float = 1.0           # WalkPlanner: a kill is worth the damage the enemy's next move would have dealt, times this
    walk_temperature : float = 0.0          # 0: always the best score; otherwise a play is drawn with weight exp(score / temperature)
    # Which enemy the targeted cards of the weighted policies go at, so damage is not spread over several:
    #   "none" any enemy | "first" the first living one | "lowest_hp" the lowest HP | "lowest_hp_block" the lowest HP + block (minions last)
    focus : str = "lowest_hp"


DEFAULT_HEURISTIC = HeuristicParams()       # what a rollout policy uses when it is called without parameters


@dataclass(frozen=True)
class SearchConfig:
    max_sims : int = 20000
    min_sims : int = 100                 # always searches at least this many simulations
    time_budget : float | None = None    # None = sim-count mode
    exploration : float = 1.0
    outcome_c : float = 2.0
    outcome_alpha : float = 0.5          # a chance node keeps at most outcome_c * visits ** outcome_alpha distinct sampled outcomes
    max_rollout_turns : int = 50
    early_exit : bool = True             # allows the sim to exit early
    prefer_info : bool = True            # among tied root moves, play the one whose outcome is not yet known (a draw) first
    rollout : RolloutPolicy = RolloutPolicy.ClaudeHeuristic
    info_bonus : float = 0.0             # largest bonus for resolving a draw / random effect early, in HP of the final score (0 = off; the idea is <= 0.5)
    reuse_tree : bool = True             # keep the part of the previous search the game actually went into (needs the same sts2_MCTS object)
    paired_scenarios : int = 300         # after the search, replay the picked move and its close rivals under the same random scenarios and keep the picked move unless a rival is significantly ahead (0 = off)
    order_check : bool = True            # after the search, try the turn's plain plays (no random outcome) in every order under the same scenarios and play first what the best order starts with (needs paired_scenarios > 0)
    paired_batch : int = 50              # the paired and order checks replay their scenarios in batches of this size and stop replaying a line once it is settled (stats.settled); 0 = always all of them
    check_workers : int = 6              # processes the paired and order checks replay their scenarios on (1 = in this process); the result does not depend on it, see parallel.py
    reward : RewardParams = field(default_factory=RewardParams)
    uct : UctParams = field(default_factory=UctParams)
    confidence : ConfidenceParams = field(default_factory=ConfidenceParams)
    potions : PotionParams = field(default_factory=PotionParams)
    heuristic : HeuristicParams = field(default_factory=HeuristicParams)
    net : NetParams = field(default_factory=NetParams)

    def tuned(self, **values) -> SearchConfig:
        """A copy with the named fields changed. A name is a field of the config itself or of one of its groups (they never share one):
        `config.tuned(max_sims=500, p_random_action=0.0, win_base=10)`."""
        own, groups = {}, {}
        for name, value in values.items():
            if name in GROUPS:
                own[name] = value
            elif name in _OWN_FIELDS:
                own[name] = value
            else:
                group = _FIELD_GROUP.get(name)
                if group is None:
                    raise KeyError(f"unknown search parameter {name!r}")
                groups.setdefault(group, {})[name] = value
        for group, changes in groups.items():
            if group in own:
                raise ValueError(f"both {group!r} and one of its fields were given")
            own[group] = dataclasses.replace(getattr(self, group), **changes)
        return dataclasses.replace(self, **own)

    def to_dict(self) -> dict:
        """Plain JSON-able form (enum keys and values by name); `from_dict` is its inverse."""
        d = {}
        for f in dataclasses.fields(self):
            value = getattr(self, f.name)
            if f.name in GROUPS:
                value = {g.name: _plain(getattr(value, g.name)) for g in dataclasses.fields(value)}
            else:
                value = _plain(value)
            d[f.name] = value
        return d

    @classmethod
    def from_dict(cls, d : dict) -> SearchConfig:
        d = dict(d)
        d["rollout"] = RolloutPolicy[d["rollout"]]
        base = cls()
        for group, group_class in GROUPS.items():
            if group in d:
                d[group] = _group_from_dict(getattr(base, group), group_class, d[group])
        return cls(**d)


DEFAULT_CONFIG = SearchConfig()           # the shipped defaults, for reading (tests compare against them)
GROUPS = {"reward" : RewardParams, "uct" : UctParams, "confidence" : ConfidenceParams, "heuristic" : HeuristicParams, "potions" : PotionParams, "net" : NetParams}
_OWN_FIELDS = {f.name for f in dataclasses.fields(SearchConfig)} - set(GROUPS)
_FIELD_GROUP = {f.name : group for group, cls in GROUPS.items() for f in dataclasses.fields(cls)}

def _plain(value):
    if isinstance(value, Enum):
        return value.name
    if isinstance(value, dict):
        return {(k.name if isinstance(k, Enum) else k) : v for k, v in value.items()}
    return value

def _group_from_dict(default, group_class, d : dict):
    out = {}
    for name, value in d.items():
        current = getattr(default, name)
        if isinstance(current, dict):         # keys are enum members: look them up by the type of the default's keys
            key_type = type(next(iter(current)))
            value = {key_type[k] if isinstance(k, str) else k : v for k, v in value.items()}
        out[name] = value
    return group_class(**out)
