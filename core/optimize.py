"""
Optimize the model's parameters on real past tournaments.

1. For each past event: load the VRS snapshot from before it, compute every
   team's factor scores (form, vs top 20, vs expectation, cold, fatigue,
   playoff dropoff), and list every match that was really played (its Bo,
   whether it was a playoff match, who won).
2. Fit the parameters so the app's own match formula gives the real winners
   the highest possible probability (maximum likelihood), with a mild pull
   toward the current values so a small sample can't produce extreme numbers.
3. Honest check: learn from the older ~70% of events, then score the newest
   ~30% that the fit never saw. Then refit on all events for the final values.

Three options are compared on events they never saw (walk-forward: train on
everything before a block of events, test on the block, for several blocks):
  current  your settings as they are
  vrs      VRS points only; just the map scale and temperatures are tuned
  tuned    VRS + the extra factors, each pulled toward 0 so it has to earn its weight
The option that predicted the unseen events best is recommended; on a near tie
the simpler "VRS only" wins. Bo3 and whole-tournament temperature are the
reference (1). The per-tournament uncertainty isn't tuned (single matches can't
measure it).
"""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field

import numpy as np

from .model import Weights, factor_scores

PARAMS = ["w_form", "w_top", "w_overperf", "w_playoff", "cold_penalty", "fatigue_per_match",
          "scale", "temp_bo1", "temp_bo5", "temp_playoffs"]
LABELS = {
    "w_form": "Last 3 months form (pts)", "w_top": "Vs top 20 (pts)",
    "w_overperf": "Results vs VRS expectation (pts)", "w_playoff": "Playoff dropoff weight (pts)",
    "cold_penalty": "Max cold penalty (pts)", "fatigue_per_match": "Fatigue per extra match (pts)",
    "scale": "Map scale", "temp_bo1": "Bo1 temperature", "temp_bo5": "Bo5 temperature",
    "temp_playoffs": "Playoff temperature",
}
BOUNDS = {"w_form": (0, 400), "w_top": (0, 400), "w_overperf": (0, 400), "w_playoff": (0, 300),
          "cold_penalty": (0, 200), "fatigue_per_match": (0, 40), "scale": (200, 4000),
          "temp_bo1": (0.9, 3.0), "temp_bo5": (0.4, 2.5), "temp_playoffs": (0.5, 2.5)}
PRIOR_SD = {"w_form": 120, "w_top": 120, "w_overperf": 150, "w_playoff": 120, "cold_penalty": 60,
            "fatigue_per_match": 12, "scale": 600, "temp_bo1": 0.5, "temp_bo5": 0.3, "temp_playoffs": 0.3}


@dataclass
class MatchData:
    pts: np.ndarray       # (n, 2) VRS points, winner first
    form: np.ndarray
    top: np.ndarray
    over: np.ndarray
    cold: np.ndarray
    fat: np.ndarray
    play: np.ndarray
    bo: np.ndarray        # 1 / 3 / 5
    playoff: np.ndarray   # 1 if playoff match
    event: np.ndarray     # event index (for the time split)

    def __len__(self):
        return len(self.bo)

    def subset(self, mask):
        return MatchData(**{k: getattr(self, k)[mask] for k in self.__dataclass_fields__})


@dataclass
class EventInfo:
    name: str
    end: str
    matches: int
    status: str = "ok"


@dataclass
class OptimizeResult:
    current: dict
    optimized: dict
    events: list = field(default_factory=list)
    n_matches: int = 0
    train_events: int = 0
    test_events: int = 0
    test_before: dict = field(default_factory=dict)    # metrics on held-out events, current params
    test_after: dict = field(default_factory=dict)     # metrics on held-out events, params fitted on older events
    all_before: dict = field(default_factory=dict)
    all_after: dict = field(default_factory=dict)
    vrs_only: dict = field(default_factory=dict)       # held-out metrics, VRS points alone
    cv: dict = field(default_factory=dict)             # held-out metrics per option: current / vrs / tuned
    candidates: dict = field(default_factory=dict)     # final parameters per option
    recommended: str = "vrs"
    folds: list = field(default_factory=list)


# =============================================================================
def event_matches(session, w: Weights) -> list[dict]:
    """Every real match of a prepared past event, with both teams' factor scores."""
    from .evaluate import n_playoff_matches

    names = set(session.names)
    ms = [m for m in session.actual.matches if m.team1 in names and m.team2 in names]
    n_po = n_playoff_matches(session.cfg) if session.format_known else 0
    scores = {n: factor_scores(f, w) for n, f in session.features.items()}
    rows = []
    for i, m in enumerate(ms):
        loser = m.team2 if m.winner == m.team1 else m.team1
        if m.winner not in scores or loser not in scores:
            continue
        rows.append({"a": scores[m.winner], "b": scores[loser],
                     "pa": session.features[m.winner].points, "pb": session.features[loser].points,
                     "bo": m.bo if m.bo in (1, 3, 5) else 3, "playoff": i >= len(ms) - n_po})
    return rows


def build(rows_by_event: list[list[dict]]) -> MatchData:
    cols = {k: [] for k in ("pts", "form", "top", "over", "cold", "fat", "play", "bo", "playoff", "event")}
    for ei, rows in enumerate(rows_by_event):
        for r in rows:
            a, b = r["a"], r["b"]
            cols["pts"].append((r["pa"], r["pb"]))
            cols["form"].append((a["form"], b["form"]))
            cols["top"].append((a["top"], b["top"]))
            cols["over"].append((a["over"], b["over"]))
            cols["cold"].append((a["cold_frac"], b["cold_frac"]))
            cols["fat"].append((a["fat_extra"], b["fat_extra"]))
            cols["play"].append((a["playoff"], b["playoff"]))
            cols["bo"].append(r["bo"])
            cols["playoff"].append(1.0 if r["playoff"] else 0.0)
            cols["event"].append(ei)
    arr = {k: np.array(v, dtype=float) for k, v in cols.items()}
    if len(arr["bo"]) == 0:
        for k in ("pts", "form", "top", "over", "cold", "fat", "play"):
            arr[k] = arr[k].reshape(0, 2)
    return MatchData(**arr)


# =============================================================================
def p_winner(p: dict, D: MatchData, fat_cap: float = 40.0, base: dict | None = None) -> np.ndarray:
    """Probability the app gives the real winner, for parameter set p."""
    def rating(i):
        return (D.pts[:, i] + p["w_form"] * D.form[:, i] + p["w_top"] * D.top[:, i]
                + p["w_overperf"] * D.over[:, i] - p["cold_penalty"] * D.cold[:, i]
                - np.minimum(fat_cap, p["fatigue_per_match"] * D.fat[:, i])
                + D.playoff * p["w_playoff"] * D.play[:, i])
    d = rating(0) - rating(1)
    temp = np.where(D.bo == 1, p["temp_bo1"], np.where(D.bo == 5, p["temp_bo5"], 1.0))
    temp = temp * np.where(D.playoff > 0, p["temp_playoffs"], 1.0)
    pm = 1.0 / (1.0 + np.power(10.0, -d / (p["scale"] * temp)))
    ps = np.where(D.bo == 1, pm, np.where(D.bo == 5, pm ** 3 * (10 - 15 * pm + 6 * pm * pm),
                                          pm * pm * (3 - 2 * pm)))
    return np.clip(ps, 1e-6, 1 - 1e-6)


def metrics(p: dict, D: MatchData) -> dict:
    if len(D) == 0:
        return {}
    pw = p_winner(p, D)
    brier = float(np.mean((1 - pw) ** 2))
    return {"matches": len(D), "accuracy": float(np.mean(np.where(pw > 0.5, 1.0, np.where(pw == 0.5, 0.5, 0.0)))),
            "brier": brier, "logloss": float(np.mean(-np.log(pw))), "match_score": 100 * (1 - brier / 0.25)}


FACTORS = ["w_form", "w_top", "w_overperf", "w_playoff", "cold_penalty", "fatigue_per_match"]
GLOBAL = ["scale", "temp_bo1", "temp_bo5", "temp_playoffs"]
# Extra factors are pulled toward 0 ("VRS only"): they have to earn their weight.
FACTOR_SD = {"w_form": 50, "w_top": 50, "w_overperf": 60, "w_playoff": 50, "cold_penalty": 25,
             "fatigue_per_match": 5}
# Scale and temperatures are pulled (gently) toward neutral values.
GLOBAL_MEAN = {"scale": 1500.0, "temp_bo1": 1.0, "temp_bo5": 1.0, "temp_playoffs": 1.0}
GLOBAL_SD = {"scale": 800.0, "temp_bo1": 0.4, "temp_bo5": 0.3, "temp_playoffs": 0.3}


def _objective(p: dict, D: MatchData, free: list) -> float:
    nll = -np.log(p_winner(p, D)).sum()
    pen = 0.0
    for k in free:
        if k in FACTOR_SD:
            pen += (p[k] / FACTOR_SD[k]) ** 2
        else:
            pen += ((p[k] - GLOBAL_MEAN[k]) / GLOBAL_SD[k]) ** 2
    return float(nll + 0.5 * pen)


def fit(D: MatchData, start: dict, free: list | None = None, rounds: int = 80) -> dict:
    """Coordinate pattern search over the `free` parameters (others stay as in `start`)."""
    free = free or PARAMS
    p = {k: float(np.clip(start[k], *BOUNDS[k])) for k in PARAMS}
    best = _objective(p, D, free)
    steps = {k: (BOUNDS[k][1] - BOUNDS[k][0]) / 8 for k in free}
    for _ in range(rounds):
        improved = False
        for k in free:
            for sgn in (1, -1):
                q = dict(p)
                q[k] = float(np.clip(p[k] + sgn * steps[k], *BOUNDS[k]))
                v = _objective(q, D, free)
                if v < best - 1e-9:
                    p, best, improved = q, v, True
        if not improved:
            steps = {k: v / 2 for k, v in steps.items()}
            if max(steps[k] / (BOUNDS[k][1] - BOUNDS[k][0]) for k in free) < 1e-3:
                break
    return p


def vrs_only_start(cur: dict) -> dict:
    p = dict(cur)
    for k in FACTORS:
        p[k] = 0.0
    return p


def fit_vrs_only(D: MatchData, cur: dict) -> dict:
    return fit(D, vrs_only_start(cur), free=GLOBAL)


def fit_tuned(D: MatchData, cur: dict) -> dict:
    return fit(D, fit_vrs_only(D, cur), free=PARAMS)


def _metrics_from(pw: np.ndarray) -> dict:
    if len(pw) == 0:
        return {}
    brier = float(np.mean((1 - pw) ** 2))
    return {"matches": len(pw), "accuracy": float(np.mean(np.where(pw > 0.5, 1.0, np.where(pw == 0.5, 0.5, 0.0)))),
            "brier": brier, "logloss": float(np.mean(-np.log(pw))), "match_score": 100 * (1 - brier / 0.25)}


def rolling_folds(n_events: int, n_folds: int = 3, first_test: float = 0.4) -> list[tuple[int, int]]:
    """
    Walk forward in time: train on every event before a block, test on the block.
    Returns [(test_start, test_end)] event-index ranges.
    """
    start = max(2, int(math.ceil(first_test * n_events)))
    if n_events - start < 1:
        return []
    k = min(n_folds, n_events - start)
    edges = np.linspace(start, n_events, k + 1).round().astype(int)
    return [(int(edges[i]), int(edges[i + 1])) for i in range(k) if edges[i + 1] > edges[i]]


def current_params(w: Weights) -> dict:
    """Current settings expressed with Bo3 / whole-tournament temperature as the reference (= 1)."""
    g3 = w.temp_global * w.temp_bo3
    return {"w_form": w.w_form, "w_top": w.w_top, "w_overperf": w.w_overperf, "w_playoff": w.w_playoff,
            "cold_penalty": w.cold_penalty, "fatigue_per_match": w.fatigue_per_match,
            "scale": w.scale * g3, "temp_bo1": w.temp_bo1 / w.temp_bo3, "temp_bo5": w.temp_bo5 / w.temp_bo3,
            "temp_playoffs": w.temp_playoffs}


def to_weights_dict(p: dict) -> dict:
    """Optimized values as Weights fields (Bo3 and whole-tournament temperature reset to 1)."""
    d = {k: float(v) for k, v in p.items()}
    d["temp_bo3"] = 1.0
    d["temp_global"] = 1.0
    return d


# =============================================================================
def run(session_cls, weights: Weights, events: list, progress=None, frac=None) -> OptimizeResult:
    """
    events: hltv.Event list (any order). progress(msg) gets text; frac(x) gets 0..1.
    """
    from .evaluate import prepare_past_session

    say = progress or (lambda *_: None)
    tick = frac or (lambda *_: None)
    events = sorted(events, key=lambda e: e.end or e.start)          # oldest first
    per_event, infos = [], []
    for i, ev in enumerate(events):
        tick(0.9 * i / max(1, len(events)))
        say(f"[{i + 1}/{len(events)}] {ev.name}")
        try:
            s = prepare_past_session(session_cls, weights, ev, fit_seeds=False,
                                     progress=lambda m, i=i: say(f"[{i + 1}/{len(events)}] {m}"))
            from .evaluate import field_strength
            if field_strength(s) < 0.5:
                infos.append(EventInfo(ev.name, ev.end, 0, "skipped: most teams are outside the VRS top 50"))
                continue
            rows = event_matches(s, s.weights)
        except Exception as e:  # noqa: BLE001
            infos.append(EventInfo(ev.name, ev.end, 0, f"skipped: {e}"))
            continue
        if not rows:
            infos.append(EventInfo(ev.name, ev.end, 0, "skipped: no matches between rated teams"))
            continue
        per_event.append(rows)
        infos.append(EventInfo(ev.name, s.actual.end or ev.end, len(rows)))

    tick(0.92)
    say("Testing on events each option never saw…")
    D = build(per_event)
    cur = current_params(weights)
    res = OptimizeResult(current=cur, optimized=dict(cur), events=infos, n_matches=len(D))
    if len(D) < 40:
        raise RuntimeError(f"Only {len(D)} usable matches were found; pick more events.")

    makers = {"current": lambda tr: cur, "vrs": lambda tr: fit_vrs_only(tr, cur), "tuned": lambda tr: fit_tuned(tr, cur)}
    n_ev = len(per_event)
    folds = rolling_folds(n_ev)
    preds = {k: [] for k in makers}
    for a_, b_ in folds:
        train = D.subset(D.event < a_)
        test = D.subset((D.event >= a_) & (D.event < b_))
        if len(train) < 30 or len(test) == 0:
            continue
        for k, mk in makers.items():
            preds[k].append(p_winner(mk(train), test))
    cv = {k: _metrics_from(np.concatenate(v)) if v else {} for k, v in preds.items()}
    res.cv = cv
    res.folds = folds
    tested = sorted({int(e) for a_, b_ in folds for e in range(a_, b_)})
    res.test_events = len(tested)
    res.train_events = n_ev - len(tested)

    tick(0.96)
    say("Refitting the options on all events…")
    res.candidates = {"current": cur, "vrs": fit_vrs_only(D, cur), "tuned": fit_tuned(D, cur)}
    # pick the option that predicted the unseen events best; on a near tie prefer the simpler one
    if all(cv.values()):
        best = min(cv, key=lambda k: cv[k]["brier"])
        tie = 0.0005                      # ~0.2 match-score points: within noise
        if cv["vrs"]["brier"] - cv[best]["brier"] <= tie:
            best = "vrs"
        res.recommended = best
    else:
        res.recommended = "vrs"
    res.optimized = res.candidates[res.recommended]
    # kept for older callers
    res.test_before, res.test_after, res.vrs_only = cv.get("current", {}), cv.get("tuned", {}), cv.get("vrs", {})
    res.all_before = metrics(cur, D)
    res.all_after = metrics(res.optimized, D)
    tick(1.0)
    return res
