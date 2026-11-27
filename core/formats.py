"""
Tournament formats.

All functions work on integer team ids (indexes into the ratings array).
`ctx.play(a, b, bo, key)` returns (winner, loser). `key` is (stage, round) and
lets the context apply locked picks from the manual simulator.

Swiss rules follow Valve's Major Supplemental Rulebook:
  * Round 1: seed 1 v 9, 2 v 10, ... 8 v 16  (i v i + n/2)
  * Teams only play teams with the same W-L record
  * Within a record group, seed order = Difficulty (Buchholz) desc, then initial seed
    Difficulty = sum over all opponents faced of (their wins - their losses)
  * Rounds 2-3: highest seed plays the lowest seed available without a rematch
  * Rounds 4-5 (6-team groups): Valve's 15-row priority table, top-most row
    that avoids rematches
  * Advancement / elimination matches are Bo3, all others Bo1
"""
from __future__ import annotations

import random
from collections import defaultdict

from .model import series_prob


class Ctx:
    """
    Plays matches.

    R          ratings (list of floats) for this simulated tournament
    scale      base map scale
    bo_temp    {1: t1, 3: t3, 5: t5} chaos multipliers per best-of (times global temp)
    pair_rules {frozenset({a, b}): (temp or None, forced_winner or None)}
    forced     {(stage, round, frozenset({a, b})): winner}  locked manual picks
    """

    def __init__(self, R, rng: random.Random, scale: float, bo_temp: dict,
                 pair_rules: dict | None = None, forced: dict | None = None,
                 stage_temp: dict | None = None, stage_bonus: dict | None = None,
                 team_temp: list | None = None):
        self.R = R
        self.rng = rng
        self.scale = scale
        self.bo_temp = bo_temp
        self.pair_rules = pair_rules or {}
        self.forced = forced or {}
        self.stage_temp = stage_temp or {}
        self.stage_bonus = stage_bonus or {}
        self.team_temp = team_temp          # [multiplier per team] or None   # {stage: [rating delta per team]} e.g. playoff dropoff

    def prob(self, a: int, b: int, bo: int, stage: str | None = None) -> float:
        """Series win probability for a over b (ignores forced results)."""
        t = self.bo_temp.get(bo, 1.0) * self.stage_temp.get(stage, 1.0)
        if self.team_temp is not None:
            t *= self.team_temp[a] * self.team_temp[b]
        rule = self.pair_rules.get(frozenset((a, b)))
        if rule and rule[0]:
            t *= rule[0]
        s = max(1e-6, self.scale * t)
        bonus = self.stage_bonus.get(stage)
        diff = self.R[b] - self.R[a]
        if bonus is not None:
            diff += bonus[b] - bonus[a]
        p = 1.0 / (1.0 + 10.0 ** (diff / s))
        return series_prob(p, bo)

    def fixed_winner(self, a: int, b: int, key) -> int | None:
        fs = frozenset((a, b))
        if key is not None:
            w = self.forced.get((key[0], key[1], fs))
            if w is not None:
                return w
        rule = self.pair_rules.get(fs)
        if rule and rule[1] is not None:
            return rule[1]
        return None

    def play(self, a: int, b: int, bo: int, key=None) -> tuple[int, int]:
        w = self.fixed_winner(a, b, key)
        if w is None:
            stage = key[0] if key else None
            w = a if self.rng.random() < self.prob(a, b, bo, stage) else b
        return (w, b if w == a else a)


# =============================================================================
# Swiss
# =============================================================================
VALVE_PRIORITY = [
    [(1, 6), (2, 5), (3, 4)],
    [(1, 6), (2, 4), (3, 5)],
    [(1, 5), (2, 6), (3, 4)],
    [(1, 5), (2, 4), (3, 6)],
    [(1, 4), (2, 6), (3, 5)],
    [(1, 4), (2, 5), (3, 6)],
    [(1, 6), (2, 3), (4, 5)],
    [(1, 5), (2, 3), (4, 6)],
    [(1, 3), (2, 6), (4, 5)],
    [(1, 3), (2, 5), (4, 6)],
    [(1, 4), (2, 3), (5, 6)],
    [(1, 3), (2, 4), (5, 6)],
    [(1, 2), (3, 6), (4, 5)],
    [(1, 2), (3, 5), (4, 6)],
    [(1, 2), (3, 4), (5, 6)],
]


def _high_low(group, played):
    if not group:
        return []
    top, rest = group[0], group[1:]
    for cand in reversed(rest):
        if cand in played[top]:
            continue
        sub = _high_low([x for x in rest if x != cand], played)
        if sub is not None:
            return [(top, cand)] + sub
    return None


def _priority(group, played):
    for row in VALVE_PRIORITY:
        pairs = [(group[a - 1], group[b - 1]) for a, b in row]
        if all(y not in played[x] for x, y in pairs):
            return pairs
    return None


def _fallback(group):
    k = len(group)
    return [(group[i], group[k - 1 - i]) for i in range(k // 2)]


def swiss_pairs(active, W, L, played, opps, init, rnd, pairing="valve"):
    """
    Pairings for one Swiss round (round 2+), given the current records.
    Valve: same-record pools, ordered by Difficulty (Buchholz) then initial seed;
    rounds 2-3 highest vs lowest without rematches; 6-team pools in rounds 4-5 use
    the priority table.
    """
    def difficulty(t):
        return sum(W[o] - L[o] for o in opps[t])

    groups = defaultdict(list)
    for t in active:
        groups[(W[t], L[t])].append(t)
    keys = sorted(groups, key=lambda k: (-(k[0] - k[1]), -k[0]))
    pairs, carry = [], []
    for k in keys:
        if pairing == "valve":
            g = sorted(groups[k], key=lambda t: (-difficulty(t), init[t]))
        else:
            g = sorted(groups[k], key=lambda t: init[t])
        g = carry + g
        carry = []
        if len(g) % 2 == 1:
            carry = [g.pop()]
        res = None
        if pairing == "valve" and rnd >= 4 and len(g) == 6:
            res = _priority(g, played)
        if res is None:
            res = _high_low(g, played)
        if res is None:
            res = _fallback(g)
        pairs.extend(res)
    return pairs


def run_swiss(ctx: Ctx, seeds: list[int], wins_needed: int = 3, bo_mode: str = "valve",
              pairing: str = "valve", stage: str = "Swiss"):
    """Returns (final_order, records{team:(w,l)}, difficulty{team:int})."""
    n = len(seeds)
    assert n % 2 == 0, "Swiss needs an even number of teams"
    losses_needed = wins_needed
    init = {t: i for i, t in enumerate(seeds)}
    W = {t: 0 for t in seeds}
    L = {t: 0 for t in seeds}
    played = {t: set() for t in seeds}
    opps = {t: [] for t in seeds}

    def difficulty(t):
        return sum(W[o] - L[o] for o in opps[t])

    def active(t):
        return W[t] < wins_needed and L[t] < losses_needed

    rnd = 1
    while True:
        act = [t for t in seeds if active(t)]
        if not act:
            break
        if rnd == 1:
            half = n // 2
            pairs = [(seeds[i], seeds[i + half]) for i in range(half)]
        else:
            pairs = swiss_pairs(act, W, L, played, opps, init, rnd, pairing)

        for a, b in pairs:
            if bo_mode == "bo3":
                bo = 3
            elif bo_mode == "bo1":
                bo = 1
            elif bo_mode == "r12bo1":          # rounds 1-2 Bo1, everything after Bo3
                bo = 1 if rnd <= 2 else 3
            else:                              # Valve: Bo3 only for advancement/elimination
                decisive = (W[a] == wins_needed - 1 or L[a] == losses_needed - 1
                            or W[b] == wins_needed - 1 or L[b] == losses_needed - 1)
                bo = 3 if decisive else 1
            win, lose = ctx.play(a, b, bo, (stage, rnd))
            W[win] += 1
            L[lose] += 1
            played[a].add(b)
            played[b].add(a)
            opps[a].append(b)
            opps[b].append(a)
        rnd += 1

    diff = {t: difficulty(t) for t in seeds}
    order = sorted(seeds, key=lambda t: (-W[t], L[t], -diff[t], init[t]))
    return order, {t: (W[t], L[t]) for t in seeds}, diff


# =============================================================================
# GSL group
# =============================================================================
def run_gsl(ctx: Ctx, seeds, bo_open=3, bo_rest=3, stage="Group"):
    a, b, c, d = seeds
    w1, l1 = ctx.play(a, d, bo_open, (stage, 1))
    w2, l2 = ctx.play(b, c, bo_open, (stage, 1))
    first, wm_loser = ctx.play(w1, w2, bo_rest, (stage, 2))
    em_winner, out = ctx.play(l1, l2, bo_rest, (stage, 2))
    second, third = ctx.play(wm_loser, em_winner, bo_rest, (stage, 3))
    order = [first, second, third, out]
    records = {first: (2, 0), second: (2, 1), third: (1, 2), out: (0, 2)}
    return order, records


# =============================================================================
# Single elimination
# =============================================================================
def bracket_order(n):
    order = [1]
    while len(order) < n:
        m = len(order) * 2
        order = [x for s in order for x in (s, m + 1 - s)]
    return order


ROUND_NAMES = {2: "Final", 4: "Semis", 8: "Quarters", 16: "Ro16", 32: "Ro32"}
ROUND_TITLES = {2: "Grand final", 4: "Semifinals", 8: "Quarterfinals", 16: "Round of 16", 32: "Round of 32"}


def run_single_elim(ctx: Ctx, seeds, bo=3, bo_final=3, stage="Playoffs"):
    """Returns (champion, reached{team:[labels]}, placement{team:'5-8'})."""
    n = len(seeds)
    assert n & (n - 1) == 0, "Bracket size must be a power of 2"
    alive = [seeds[s - 1] for s in bracket_order(n)]
    reached = {t: [ROUND_NAMES.get(n, f"Ro{n}")] for t in seeds}
    place = {}
    size, rnd = n, 1
    while size > 1:
        nxt = []
        this_bo = bo_final if size == 2 else bo
        for i in range(0, size, 2):
            w, l = ctx.play(alive[i], alive[i + 1], this_bo, (stage, rnd))
            nxt.append(w)
            place[l] = "2" if size == 2 else f"{size // 2 + 1}-{size}"
        size //= 2
        rnd += 1
        for t in nxt:
            reached[t].append("Champion" if size == 1 else ROUND_NAMES.get(size, f"Ro{size}"))
        alive = nxt
    place[alive[0]] = "1"
    return alive[0], reached, place


# =============================================================================
# Round robin
# =============================================================================
def run_round_robin(ctx: Ctx, seeds, bo=1, stage="Round robin"):
    wins = {t: 0 for t in seeds}
    for i in range(len(seeds)):
        for j in range(i + 1, len(seeds)):
            w, _ = ctx.play(seeds[i], seeds[j], bo, (stage, 1))
            wins[w] += 1
    tie = {t: ctx.rng.random() for t in seeds}
    order = sorted(seeds, key=lambda t: (-wins[t], tie[t]))
    n = len(seeds)
    return order, {t: (wins[t], n - 1 - wins[t]) for t in seeds}


# =============================================================================
# Helpers
# =============================================================================
def snake_groups(seeds, n_groups):
    groups = [[] for _ in range(n_groups)]
    for i, t in enumerate(seeds):
        r, c = divmod(i, n_groups)
        groups[c if r % 2 == 0 else n_groups - 1 - c].append(t)
    return groups


def record_placements(order, records, offset=0) -> dict:
    """Teams sharing a record share a placement range, e.g. three 2-3 teams -> '9-11'."""
    out, i = {}, 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and records[order[j + 1]] == records[order[i]]:
            j += 1
        lo, hi = offset + i + 1, offset + j + 1
        lab = f"{lo}" if lo == hi else f"{lo}-{hi}"
        for t in order[i:j + 1]:
            out[t] = lab
        i = j + 1
    return out
