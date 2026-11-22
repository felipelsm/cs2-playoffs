"""
Automatic parameter selection.

Back-test: for each pair of consecutive monthly VRS snapshots (old -> new),
compute every top-N team's features as of the OLD snapshot, then look at the
matches those teams actually played between the two snapshots (taken from the
NEW snapshot's match lists). Fit the model weights and the scale by maximum
likelihood, with a mild pull toward sensible defaults so a noisy month can't
produce crazy weights.

Playoff dropoff is fitted the same way: a future match counts as "late-event"
for a team if it was within `late_days` of the end of an event that team cashed
at (event dates come from the NEW snapshot).
"""
from __future__ import annotations

import datetime as dt
import json
import math
from dataclasses import dataclass

import numpy as np

from .data_vrs import VRSData, compute_features, list_snapshot_dates, _cache
from .model import Weights, factor_scores, series_prob

PARAMS = ["w_form", "w_top", "w_overperf", "cold_penalty", "fatigue_per_match", "w_playoff", "series_scale"]
BOUNDS = {
    "w_form": (0, 400), "w_top": (0, 400), "w_overperf": (0, 400), "cold_penalty": (0, 200),
    "fatigue_per_match": (0, 40), "w_playoff": (0, 300), "series_scale": (200, 1500),
}
PRIOR_MEAN = {"w_form": 80, "w_top": 80, "w_overperf": 120, "cold_penalty": 40,
              "fatigue_per_match": 8, "w_playoff": 80, "series_scale": 450}
PRIOR_SD = {"w_form": 120, "w_top": 120, "w_overperf": 150, "cold_penalty": 60,
            "fatigue_per_match": 12, "w_playoff": 120, "series_scale": 300}


@dataclass
class Dataset:
    pts: np.ndarray       # (n, 2)
    form: np.ndarray
    top: np.ndarray
    over: np.ndarray
    cold: np.ndarray
    fat: np.ndarray
    play: np.ndarray      # playoff score
    late: np.ndarray      # 1 if this match was late-event for that team
    y: np.ndarray         # 1 if team 0 won
    windows: int


def build_dataset(n_snapshots: int = 4, top_n: int = 60, progress=None) -> Dataset:
    dates = list_snapshot_dates(n_snapshots + 1)
    snaps = [VRSData.load(d) for d in dates]                    # newest first
    w = Weights()
    rows = {k: [] for k in ("pts", "form", "top", "over", "cold", "fat", "play", "late", "y")}
    total_steps = sum(min(top_n, len(s.ranked_teams())) for s in snaps)
    done = [0]

    def prog(_d, _t):
        done[0] += 1
        if progress:
            progress(done[0], total_steps)

    for s in snaps:
        s.load_histories(s.ranked_teams(top_n), progress=prog)

    windows = 0
    for new, old in zip(snaps[:-1], snaps[1:]):
        names = [t.name for t in old.ranked_teams(top_n)]
        nameset = set(names)
        feats = {n: compute_features(old, old.get(n), old.date, w.recent_days, w.top_n,
                                     w.fatigue_window, w.late_days) for n in names}
        scores = {n: factor_scores(f, w) for n, f in feats.items()}
        events = {}
        for n in names:
            t = new.get(n)
            events[n] = [dt.date.fromisoformat(e) for e in (t.event_dates if t else [])]

        seen = set()
        got = 0
        for n in names:
            t = new.get(n)
            if not t or not t.loaded:
                continue
            for m in t.matches:
                d = dt.date.fromisoformat(m.date)
                if not (old.date < d <= new.date) or m.opponent not in nameset or m.opponent == n:
                    continue
                key = m.match_id or (m.date, *sorted((n, m.opponent)))
                if key in seen:
                    continue
                seen.add(key)
                a, b = n, m.opponent
                sa, sb = scores[a], scores[b]
                rows["pts"].append((feats[a].points, feats[b].points))
                rows["form"].append((sa["form"], sb["form"]))
                rows["top"].append((sa["top"], sb["top"]))
                rows["over"].append((sa["over"], sb["over"]))
                rows["cold"].append((sa["cold_frac"], sb["cold_frac"]))
                rows["fat"].append((sa["fat_extra"], sb["fat_extra"]))
                rows["play"].append((sa["playoff"], sb["playoff"]))
                rows["late"].append(tuple(
                    float(any(0 <= (e - d).days <= w.late_days for e in events[x])) for x in (a, b)))
                rows["y"].append(1.0 if m.win else 0.0)
                got += 1
        if got:
            windows += 1

    arr = {k: np.array(v, dtype=float) for k, v in rows.items()}
    return Dataset(**arr, windows=windows)


def _nll(p: dict, D: Dataset, fat_cap: float = 40.0) -> float:
    def rating(i):
        return (D.pts[:, i] + p["w_form"] * D.form[:, i] + p["w_top"] * D.top[:, i]
                + p["w_overperf"] * D.over[:, i] - p["cold_penalty"] * D.cold[:, i]
                - np.minimum(fat_cap, p["fatigue_per_match"] * D.fat[:, i])
                + D.late[:, i] * p["w_playoff"] * D.play[:, i])
    d = rating(0) - rating(1)
    pr = 1.0 / (1.0 + np.power(10.0, -d / p["series_scale"]))
    pr = np.clip(pr, 1e-6, 1 - 1e-6)
    ll = D.y * np.log(pr) + (1 - D.y) * np.log(1 - pr)
    prior = sum(((p[k] - PRIOR_MEAN[k]) / PRIOR_SD[k]) ** 2 for k in PARAMS) * 0.5
    return -ll.sum() + prior


def _logloss(p: dict, D: Dataset) -> float:
    prior = sum(((p[k] - PRIOR_MEAN[k]) / PRIOR_SD[k]) ** 2 for k in PARAMS) * 0.5
    return float((_nll(p, D) - prior) / len(D.y))


def _baseline_logloss(D: Dataset) -> float:
    d = D.pts[:, 0] - D.pts[:, 1]
    pr = np.clip(1.0 / (1.0 + np.power(10.0, -d / 400.0)), 1e-6, 1 - 1e-6)
    return float(-(D.y * np.log(pr) + (1 - D.y) * np.log(1 - pr)).mean())


def fit(D: Dataset) -> tuple[dict, float]:
    p = dict(PRIOR_MEAN)
    best = _nll(p, D)
    steps = {k: (BOUNDS[k][1] - BOUNDS[k][0]) / 8 for k in PARAMS}
    for _ in range(60):
        improved = False
        for k in PARAMS:
            for sgn in (1, -1):
                q = dict(p)
                q[k] = float(np.clip(p[k] + sgn * steps[k], *BOUNDS[k]))
                v = _nll(q, D)
                if v < best - 1e-9:
                    p, best, improved = q, v, True
        if not improved:
            steps = {k: s / 2 for k, s in steps.items()}
            if max(steps[k] / (BOUNDS[k][1] - BOUNDS[k][0]) for k in PARAMS) < 1e-3:
                break
    return p, best


def series_to_map_scale(series_scale: float) -> float:
    """Map scale whose Bo3 curve best matches a series-level logistic."""
    d = np.linspace(-600, 600, 121)
    target = 1 / (1 + 10 ** (-d / series_scale))
    best, best_s = 1e9, 700.0
    for s in np.arange(200, 3000, 10):
        pm = 1 / (1 + 10 ** (-d / s))
        err = float(((series_prob(pm, 3) - target) ** 2).sum())
        if err < best:
            best, best_s = err, float(s)
    return best_s


def auto_weights(progress=None, use_cache: bool = True) -> Weights:
    latest = list_snapshot_dates(1)[0]
    cache = _cache(f"calibration_{latest}.json")
    if use_cache and cache.exists():
        return Weights.from_dict(json.loads(cache.read_text()))

    D = build_dataset(progress=progress)
    w = Weights()
    n = len(D.y)
    if n < 60:
        w.calib_note = f"Not enough back-test matches ({n}); using defaults."
        return w
    p, best = fit(D)
    w.w_form, w.w_top, w.w_overperf = p["w_form"], p["w_top"], p["w_overperf"]
    w.cold_penalty, w.fatigue_per_match, w.w_playoff = p["cold_penalty"], p["fatigue_per_match"], p["w_playoff"]
    w.scale = series_to_map_scale(p["series_scale"])
    model_ll = _logloss(p, D)
    vrs_only = {k: 0.0 for k in PARAMS}
    vrs_only["series_scale"] = min(np.arange(200, 3000, 10),
                                   key=lambda s_: _logloss({**vrs_only, "series_scale": s_}, D))
    vrs_ll = _logloss(vrs_only, D)
    w.calibrated = True
    w.calib_note = (f"Fitted on {n} matches from {D.windows} monthly back-tests. "
                    f"Log-loss {model_ll:.3f} vs {vrs_ll:.3f} for VRS points alone (lower is better).")
    cache.write_text(json.dumps(w.as_dict()))
    return w
