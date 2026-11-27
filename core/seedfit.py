"""
Recover the real seed order of a past Swiss stage from its results.

Why: organizers seed from things the VRS can't show. Example: in a Major's
Stage 3, seeds 9-16 are the Stage 2 advancers ordered by their Stage 2 results.
Round 1 only fixes who plays whom (seed i vs seed i + n/2); from round 2 on,
pairings depend on the full seed order ("highest seed vs lowest seed" in each
record pool, Buchholz, the priority table).

How: the real schedule is split into rounds (each team's k-th match is in
round k). For a candidate seed order, every round is checked on its own: start
from the REAL records after the previous rounds, ask the app's pairing rules who
would play, and count how many of those pairings really happened. Because each
round is judged independently, the score changes smoothly with the seed order,
and a simulated-annealing search can climb to an order that reproduces the
whole schedule.
"""
from __future__ import annotations

import math
import random

from .formats import swiss_pairs


class SwissHistory:
    """The real Swiss schedule, split into rounds, with the records before each round."""

    def __init__(self, matches, teams: list):
        self.teams = list(teams)
        tset = set(teams)
        cnt = {t: 0 for t in teams}
        rounds: dict[int, list] = {}
        for m in matches:
            a, b = m.team1, m.team2
            if a not in tset or b not in tset:
                continue
            r = max(cnt[a], cnt[b]) + 1
            cnt[a] += 1
            cnt[b] += 1
            rounds.setdefault(r, []).append((a, b, m.winner))
        self.rounds = [rounds[r] for r in sorted(rounds)]
        self.total = sum(len(r) for r in self.rounds)
        # state before each round
        W = {t: 0 for t in teams}
        L = {t: 0 for t in teams}
        played = {t: set() for t in teams}
        opps = {t: [] for t in teams}
        self.states = []
        for rm in self.rounds:
            active = [t for t in teams if any(t in (a, b) for a, b, _ in rm)]
            self.states.append((active, dict(W), dict(L), {k: set(v) for k, v in played.items()},
                                {k: list(v) for k, v in opps.items()}))
            for a, b, w in rm:
                lose = b if w == a else a
                W[w] += 1
                L[lose] += 1
                played[a].add(b)
                played[b].add(a)
                opps[a].append(b)
                opps[b].append(a)
        self.final = (W, L, opps)
        self.real = [{frozenset((a, b)) for a, b, _ in rm} for rm in self.rounds]

    def score(self, order: list, pairing: str = "valve") -> int:
        """How many real matches the seed order explains (round by round, from real records)."""
        init = {t: i for i, t in enumerate(order)}
        h = len(order) // 2
        got = 0
        for r, (state, real) in enumerate(zip(self.states, self.real), start=1):
            if r == 1:
                pred = {frozenset((order[i], order[i + h])) for i in range(h)}
            else:
                active, W, L, played, opps = state
                pred = {frozenset(p) for p in swiss_pairs(active, W, L, played, opps, init, r, pairing)}
            got += len(pred & real)
        return got

    def advancers(self, order: list, wins: int = 3) -> list:
        """Teams that advanced, in Valve's final seed order (record, Difficulty, initial seed)."""
        W, L, opps = self.final
        init = {t: i for i, t in enumerate(order)}
        diff = {t: sum(W[o] - L[o] for o in opps[t]) for t in self.teams}
        fin = sorted(self.teams, key=lambda t: (-W[t], L[t], -diff[t], init.get(t, 99)))
        return [t for t in fin if W[t] >= wins]


def _moves(n: int, top_only: bool):
    """All neighbor moves that keep round 1 (seed i vs i + n/2) intact."""
    h = n // 2
    mv = []
    for i in range(h):
        for j in range(h):
            if i == j:
                continue
            if i < j:
                mv.append(("swap", i, j))
            mv.append(("move", i, j))
        if not top_only:
            mv.append(("flip", i, i))
    return mv


def _apply(o: list, m, top_only: bool) -> list:
    kind, i, j = m
    n = len(o)
    h = n // 2
    top, bot = o[:h], o[h:]
    if kind == "flip":
        top[i], bot[i] = bot[i], top[i]
    elif kind == "swap":
        top[i], top[j] = top[j], top[i]
        if not top_only:
            bot[i], bot[j] = bot[j], bot[i]
    else:                                   # move pair i to position j
        t = top.pop(i)
        top.insert(j, t)
        if not top_only:
            b = bot.pop(i)
            bot.insert(j, b)
    return top + bot


def fit_swiss_order(order: list, hist: SwissHistory, pairing: str = "valve", top_only: bool = False,
                    kicks: int = 5000, seed: int = 0, time_limit: float = 8.0):
    """
    Best seed order for one Swiss stage (iterated local search).
    top_only=True: only the top half may be reordered (bottom half fixed, e.g. Major
    Stage 2/3 where seeds 9-16 come from the previous stage's results).
    Returns (order, matches_explained, total_matches).
    """
    import time as _time

    t0 = _time.time()
    rng = random.Random(seed)
    n = len(order)
    total = hist.total
    moves = _moves(n, top_only)

    def descend(o):
        sc = hist.score(o, pairing)
        while True:
            best_m, best_sc = None, sc
            for m in moves:
                c = hist.score(_apply(o, m, top_only), pairing)
                if c > best_sc:
                    best_m, best_sc = m, c
            if best_m is None or sc >= total:
                return o, sc
            o, sc = _apply(o, best_m, top_only), best_sc

    best_o, best_s = descend(list(order))
    cur_o, cur_s = best_o, best_s
    stale = 0
    h = n // 2
    for _ in range(kicks):
        if best_s >= total or _time.time() - t0 > time_limit:
            break
        if stale >= 25:
            # restart: random order of the round-1 pairs (and, unless fixed, random orientation)
            idx = list(range(h))
            rng.shuffle(idx)
            top = [order[i] for i in idx]
            bot = [order[i + h] for i in idx] if not top_only else order[h:]
            if not top_only:
                for i in range(h):
                    if rng.random() < 0.5:
                        top[i], bot[i] = bot[i], top[i]
            cur_o, cur_s = descend(top + bot)
            stale = 0
        else:
            k = list(cur_o)
            for _ in range(rng.randint(2, 4)):
                k = _apply(k, rng.choice(moves), top_only)
            k, ks = descend(k)
            if ks >= cur_s:
                cur_o, cur_s = k, ks
            stale += 1
        if cur_s > best_s:
            best_o, best_s = cur_o, cur_s
            stale = 0
    return best_o, best_s, total
