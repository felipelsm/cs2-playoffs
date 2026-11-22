"""
Tournament definitions (formats glued together), the Monte Carlo runner and
the step-by-step manual simulator.

A tournament's `simulate(ctx, rec)` plays one full event and calls
`rec(stage, team_id, label)` for every outcome worth counting. Every event also
records a final "Placement" label per team (e.g. "1", "2", "3-4", "9-11").
"""
from __future__ import annotations

import random
import time
from collections import defaultdict
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .formats import (
    Ctx, run_swiss, run_gsl, run_single_elim, run_round_robin, snake_groups,
    record_placements, ROUND_NAMES,
)

PLACEMENT = "Placement"


def swiss_labels(wins: int) -> list[str]:
    adv = [f"{wins}-{l}" for l in range(wins)]
    out = [f"{w}-{wins}" for w in reversed(range(wins))]
    return adv + out


def _rec_bracket(rec, stage, reached):
    for t, labs in reached.items():
        for lab in labs:
            rec(stage, t, lab)


def _rec_place(rec, place: dict):
    for t, lab in place.items():
        rec(PLACEMENT, t, lab)


# =============================================================================
# Tournament types
# =============================================================================
@dataclass
class SwissEvent:
    seeds: list[int]
    wins: int = 3
    bo_mode: str = "valve"
    pairing: str = "valve"
    playoffs: bool = False
    playoff_bo: int = 3
    final_bo: int = 3
    name: str = "Swiss"

    def stages(self):
        s = [(self.name, swiss_labels(self.wins) + ["Advance"])]
        if self.playoffs:
            s.append(("Playoffs", ["Quarters", "Semis", "Final", "Champion"]))
        return s

    def simulate(self, ctx: Ctx, rec):
        order, records, _ = run_swiss(ctx, self.seeds, self.wins, self.bo_mode, self.pairing, self.name)
        for t, (w, l) in records.items():
            rec(self.name, t, f"{w}-{l}")
            if w == self.wins:
                rec(self.name, t, "Advance")
        adv = [t for t in order if records[t][0] == self.wins]
        elim = [t for t in order if records[t][0] != self.wins]
        n = len(adv)
        if self.playoffs and n >= 2 and n & (n - 1) == 0:
            _, reached, place = run_single_elim(ctx, adv, self.playoff_bo, self.final_bo, "Playoffs")
            _rec_bracket(rec, "Playoffs", reached)
            _rec_place(rec, place)
            _rec_place(rec, record_placements(elim, records, offset=n))
        else:
            _rec_place(rec, record_placements(order, records))


@dataclass
class ValveMajor:
    stage1: list[int]
    stage2_inv: list[int]
    stage3_inv: list[int]
    final_bo: int = 3

    def stages(self):
        lab = swiss_labels(3) + ["Advance"]
        return [
            ("Stage 1", lab),
            ("Stage 2", ["Plays"] + lab),
            ("Stage 3", ["Plays"] + lab),
            ("Playoffs", ["Quarters", "Semis", "Final", "Champion"]),
        ]

    def _stage(self, ctx, name, seeds, rec, offset):
        order, records, _ = run_swiss(ctx, seeds, 3, "valve", "valve", name)
        for t, (w, l) in records.items():
            rec(name, t, f"{w}-{l}")
            if name != "Stage 1":
                rec(name, t, "Plays")
            if w == 3:
                rec(name, t, "Advance")
        elim = [t for t in order if records[t][0] != 3]
        _rec_place(rec, record_placements(elim, records, offset=offset))
        return [t for t in order if records[t][0] == 3]

    def simulate(self, ctx: Ctx, rec):
        a1 = self._stage(ctx, "Stage 1", self.stage1, rec, 24)
        a2 = self._stage(ctx, "Stage 2", self.stage2_inv + a1, rec, 16)
        a3 = self._stage(ctx, "Stage 3", self.stage3_inv + a2, rec, 8)
        _, reached, place = run_single_elim(ctx, a3, 3, self.final_bo, "Playoffs")
        _rec_bracket(rec, "Playoffs", reached)
        _rec_place(rec, place)


@dataclass
class GSLEvent:
    seeds: list[int]
    group_bo_open: int = 3
    group_bo_rest: int = 3
    playoffs: bool = True
    final_bo: int = 3

    def stages(self):
        s = [("Groups", ["2-0", "2-1", "1-2", "0-2", "Advance", "Group winner"])]
        if self.playoffs:
            n = len(self.seeds) // 2
            labs = (["Quarters"] if n >= 8 else []) + ["Semis", "Final", "Champion"]
            s.append(("Playoffs", labs))
        return s

    def simulate(self, ctx: Ctx, rec):
        groups = snake_groups(self.seeds, len(self.seeds) // 4)
        firsts, seconds, thirds, fourths = [], [], [], []
        # play all groups round by round (lockstep) so the manual simulator
        # shows every group's openers together
        st, bo1, bo2 = "Groups", self.group_bo_open, self.group_bo_rest
        r1 = [(ctx.play(g[0], g[3], bo1, (st, 1)), ctx.play(g[1], g[2], bo1, (st, 1))) for g in groups]
        r2 = [(ctx.play(m1[0], m2[0], bo2, (st, 2)), ctx.play(m1[1], m2[1], bo2, (st, 2))) for m1, m2 in r1]
        results = []
        for wm, em in r2:
            first, wm_loser = wm
            em_winner, out = em
            second, third = ctx.play(wm_loser, em_winner, bo2, (st, 3))
            results.append(([first, second, third, out],
                            {first: (2, 0), second: (2, 1), third: (1, 2), out: (0, 2)}))
        for order, records in results:
            for t, (w, l) in records.items():
                rec("Groups", t, f"{w}-{l}")
            rec("Groups", order[0], "Group winner")
            rec("Groups", order[0], "Advance")
            rec("Groups", order[1], "Advance")
            firsts.append(order[0]); seconds.append(order[1])
            thirds.append(order[2]); fourths.append(order[3])
        adv = firsts + seconds
        n, k = len(adv), len(groups)
        if self.playoffs and n >= 2 and n & (n - 1) == 0:
            _, reached, place = run_single_elim(ctx, adv, 3, self.final_bo, "Playoffs")
            _rec_bracket(rec, "Playoffs", reached)
            _rec_place(rec, place)
        else:
            _rec_place(rec, {t: str(i + 1) for i, t in enumerate(adv)})

        def rng_lab(lo, hi):
            return str(lo) if lo == hi else f"{lo}-{hi}"
        for t in thirds:
            rec(PLACEMENT, t, rng_lab(n + 1, n + k))
        for t in fourths:
            rec(PLACEMENT, t, rng_lab(n + k + 1, n + 2 * k))


@dataclass
class BracketEvent:
    seeds: list[int]
    bo: int = 3
    final_bo: int = 3

    def stages(self):
        labs, size = [], len(self.seeds)
        while size >= 2:
            labs.append(ROUND_NAMES.get(size, f"Ro{size}"))
            size //= 2
        return [("Bracket", labs + ["Champion"])]

    def simulate(self, ctx: Ctx, rec):
        _, reached, place = run_single_elim(ctx, self.seeds, self.bo, self.final_bo, "Bracket")
        _rec_bracket(rec, "Bracket", reached)
        _rec_place(rec, place)


@dataclass
class RoundRobinEvent:
    seeds: list[int]
    bo: int = 1
    advance: int = 2

    def stages(self):
        n = len(self.seeds)
        return [("Round robin", [f"{n - 1 - l}-{l}" for l in range(n)] + ["1st", "Advance"])]

    def simulate(self, ctx: Ctx, rec):
        order, records = run_round_robin(ctx, self.seeds, self.bo, "Round robin")
        for t, (w, l) in records.items():
            rec("Round robin", t, f"{w}-{l}")
        rec("Round robin", order[0], "1st")
        for t in order[: self.advance]:
            rec("Round robin", t, "Advance")
        _rec_place(rec, {t: str(i + 1) for i, t in enumerate(order)})


# =============================================================================
# Placement helpers
# =============================================================================
def place_bounds(lab: str) -> tuple[int, int]:
    a, _, b = lab.partition("-")
    return int(a), int(b or a)


def place_mid(lab: str) -> float:
    lo, hi = place_bounds(lab)
    return (lo + hi) / 2


# =============================================================================
# Monte Carlo runner
# =============================================================================
@dataclass
class MCResult:
    tables: dict[str, pd.DataFrame]     # per stage: outcome probabilities (+ Exp. record, Most likely)
    stage_labels: dict[str, list[str]]  # probability columns of each stage table
    placement: pd.DataFrame             # P(each final placement) + Expected place
    overview: pd.DataFrame              # placement table + Exp. rank + Most likely finish
    n_sims: int
    seconds: float


def run_monte_carlo(
    event,
    team_names: list[str],
    ratings: np.ndarray,
    scale: float,
    noise_sd: float,
    bo_temp: dict,
    pair_rules: dict | None = None,
    forced: dict | None = None,
    stage_temp: dict | None = None,
    stage_bonus: dict | None = None,
    n_sims: int = 10000,
    seed: int | None = None,
    progress=None,
) -> MCResult:
    t0 = time.time()
    rng = random.Random(seed)
    nrng = np.random.default_rng(seed)
    counts = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))

    def rec(stage, team, label):
        counts[stage][team][label] += 1

    k = len(team_names)
    for i in range(n_sims):
        r = ratings + (nrng.normal(0.0, noise_sd, k) if noise_sd > 0 else 0.0)
        ctx = Ctx(r.tolist(), rng, scale, bo_temp, pair_rules, forced, stage_temp, stage_bonus)
        event.simulate(ctx, rec)
        if progress and i % 500 == 0:
            progress(i / n_sims)

    tables, stage_labels = {}, {}
    for stage, labels in event.stages():
        stage_labels[stage] = labels
        rec_labs = [l for l in labels if "-" in l and l.replace("-", "").isdigit()]
        rows = []
        for t in sorted(counts[stage].keys()):
            row = {"Team": team_names[t]}
            for lab in labels:
                row[lab] = counts[stage][t].get(lab, 0) / n_sims
            if rec_labs:
                tot = sum(row[l] for l in rec_labs)
                if tot > 0:
                    ew = sum(row[l] * int(l.split("-")[0]) for l in rec_labs) / tot
                    el = sum(row[l] * int(l.split("-")[1]) for l in rec_labs) / tot
                    row["Exp. record"] = f"{ew:.1f}-{el:.1f}"
                    row["Most likely"] = max(rec_labs, key=lambda l: row[l])
            rows.append(row)
        df = pd.DataFrame(rows)
        if not df.empty:
            sort_col = "Champion" if "Champion" in df else ("Advance" if "Advance" in df else labels[0])
            df = df.sort_values(sort_col, ascending=False).reset_index(drop=True)
        tables[stage] = df

    # placement table + expected placement
    labs = sorted({l for t in counts[PLACEMENT] for l in counts[PLACEMENT][t]}, key=place_bounds)
    rows = []
    for t in range(k):
        c = counts[PLACEMENT].get(t, {})
        row = {"Team": team_names[t]}
        exp = 0.0
        for lab in labs:
            p = c.get(lab, 0) / n_sims
            row[lab] = p
            exp += p * place_mid(lab)
        row["Expected place"] = exp
        rows.append(row)
    placement = pd.DataFrame(rows).sort_values("Expected place").reset_index(drop=True)

    # overview: expected rank, most likely finish, then P(each placement)
    ov = placement.copy()
    ov.insert(1, "Exp. rank", range(1, len(ov) + 1))
    ov["Most likely finish"] = ov[labs].idxmax(axis=1) if labs else ""

    if progress:
        progress(1.0)
    return MCResult(tables=tables, stage_labels=stage_labels, placement=placement, overview=ov,
                    n_sims=n_sims, seconds=time.time() - t0)


def expected_outcome(placement: pd.DataFrame) -> pd.DataFrame:
    """
    One consistent 'most likely' finish: teams sorted by expected placement,
    then dropped into the placement slots in order (2 teams in '3-4', etc).
    """
    labs = [c for c in placement.columns if c not in ("Team", "Expected place")]
    slots = []
    for lab in labs:
        lo, hi = place_bounds(lab)
        slots += [lab] * (hi - lo + 1)
    ordered = placement.sort_values("Expected place").reset_index(drop=True)
    rows = []
    for i, r in ordered.iterrows():
        lab = slots[i] if i < len(slots) else "?"
        rows.append({
            "Place": lab,
            "Team": r["Team"],
            "Expected place": round(r["Expected place"], 2),
            "Chance of exactly this place": r.get(lab, 0.0),
        })
    return pd.DataFrame(rows)


def expected_swiss_table(df: pd.DataFrame, wins: int = 3) -> pd.DataFrame:
    """Fill Swiss record slots (3-0 x2, 3-1 x3, ...) by expected wins."""
    recs = swiss_labels(wins)
    plays = df["Plays"] if "Plays" in df else 1.0
    exp_w = sum(df[r] * int(r.split("-")[0]) for r in recs) / np.maximum(plays, 1e-9)
    exp_l = sum(df[r] * int(r.split("-")[1]) for r in recs) / np.maximum(plays, 1e-9)
    t = pd.DataFrame({"Team": df["Team"], "Expected W": exp_w, "Expected L": exp_l})
    if "Plays" in df:
        t = t[df["Plays"] > 0.999].copy()   # only teams guaranteed to be in this stage
    t = t.sort_values(["Expected W", "Expected L"], ascending=[False, True]).reset_index(drop=True)
    n = len(t)
    # slot sizes for the standard 16-team, 3-win Swiss; otherwise just show expectation
    sizes = {16: [2, 3, 3, 3, 3, 2]}.get(n) if wins == 3 else None
    if sizes:
        slots = [r for r, s in zip(recs, sizes) for _ in range(s)]
        t.insert(0, "Most likely record", slots)
        t["Chance of that record"] = [
            float(df.set_index("Team").loc[name, rec]) for name, rec in zip(t["Team"], slots)
        ]
    return t


# =============================================================================
# Manual (HLTV-style) simulator
# =============================================================================
class _Stop(Exception):
    pass


class ManualCtx(Ctx):
    """
    Replays the event using locked picks. Records every match it sees. At the
    first match with no pick, it keeps recording the rest of that round (those
    matches are independent) and stops when the next round would start.
    """

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.matches = []
        self.pending_key = None

    def play(self, a, b, bo, key=None):
        if self.pending_key is not None and key != self.pending_key:
            raise _Stop
        fixed = self.fixed_winner(a, b, key)
        rule = self.pair_rules.get(frozenset((a, b)))
        from_rule = fixed is not None and self.forced.get((key[0], key[1], frozenset((a, b)))) is None
        p = self.prob(a, b, bo, key[0])
        self.matches.append({"stage": key[0], "round": key[1], "a": a, "b": b, "bo": bo,
                             "p": p, "winner": fixed, "by_rule": from_rule and bool(rule)})
        w = fixed
        if w is None:
            self.pending_key = key
            w = a if p >= 0.5 else b      # provisional, never shown
        return (w, b if w == a else a)


def manual_walk(event, ratings, scale, bo_temp, pair_rules, forced, stage_temp=None, stage_bonus=None):
    """Returns (matches, done, final_placement or None)."""
    ctx = ManualCtx(list(ratings), random.Random(0), scale, bo_temp, pair_rules, forced, stage_temp, stage_bonus)
    place = {}

    def rec(stage, team, label):
        if stage == PLACEMENT:
            place[team] = label

    try:
        event.simulate(ctx, rec)
    except _Stop:
        pass
    done = ctx.pending_key is None
    return ctx.matches, done, (place if done else None)
