"""
Win-probability model.

Each team gets an adjusted rating (VRS-point units):

  rating = VRS points
         + w_form     x form_score       (shrunk 3-month win rate, scaled to -1..1)
         + w_top      x top20_score      (shrunk win rate vs top 20, -1..1)
         + w_overperf x overperf_score   (results vs VRS expectation, -1..1)
         - cold penalty                  (no matches for a while)
         - fatigue penalty               (too many matches recently)
         + manual adjustment

In playoff stages it also gets:
         + w_playoff  x playoff_score    (late-event results minus the rest, -1..1)

Map win probability:  p = 1 / (1 + 10^((rating_B - rating_A) / effective_scale))
Series:  Bo1 = p,  Bo3 = p^2 (3 - 2p),  Bo5 = p^3 (10 - 15p + 6p^2)

All the weights are auto-calibrated from past VRS snapshots (see calibrate.py);
the defaults below are only used until calibration finishes or if it fails.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict, fields

import numpy as np

from .data_vrs import TeamFeatures


@dataclass
class Weights:
    w_form: float = 80.0
    w_top: float = 80.0
    w_overperf: float = 120.0
    w_playoff: float = 80.0
    shrink_k: float = 6.0
    playoff_k: float = 10.0

    cold_after_days: int = 28
    cold_full_days: int = 60
    cold_penalty: float = 40.0

    fatigue_window: int = 14
    fatigue_threshold: int = 8
    fatigue_per_match: float = 8.0
    fatigue_cap: float = 40.0

    scale: float = 700.0            # map-level logistic scale
    noise_sd: float = 40.0          # per-tournament rating uncertainty

    temp_global: float = 1.0
    temp_bo1: float = 1.25
    temp_bo3: float = 1.0
    temp_bo5: float = 0.9
    temp_playoffs: float = 1.0

    recent_days: int = 90
    top_n: int = 20
    late_days: int = 3

    calibrated: bool = False
    calib_note: str = ""

    def bo_temp(self) -> dict:
        g = self.temp_global
        return {1: g * self.temp_bo1, 3: g * self.temp_bo3, 5: g * self.temp_bo5}

    def as_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Weights":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


def shrunk_rate(w: int, n: int, k: float) -> float:
    return (w + 0.5 * k) / (n + k) if (n + k) > 0 else 0.5


def factor_scores(f: TeamFeatures, w: Weights) -> dict:
    """Raw factor values on a -1..1 scale (plus penalties in points)."""
    form = (shrunk_rate(f.w_recent, f.n_recent, w.shrink_k) - 0.5) * 2
    top = (shrunk_rate(f.w_top, f.n_top, w.shrink_k) - 0.5) * 2
    over = float(np.clip(f.overperf * 2, -1, 1))

    if f.days_since_last is None:
        cold_frac = 1.0
    elif f.days_since_last > w.cold_after_days:
        span = max(1, w.cold_full_days - w.cold_after_days)
        cold_frac = min(1.0, (f.days_since_last - w.cold_after_days) / span)
    else:
        cold_frac = 0.0
    extra = max(0, f.matches_window - w.fatigue_threshold)

    diff = f.late_resid - f.early_resid if f.n_late and f.n_early else 0.0
    shrink = f.n_late / (f.n_late + w.playoff_k) if f.n_late else 0.0
    playoff = float(np.clip(diff * shrink * 2, -1, 1))
    return {"form": form, "top": top, "over": over, "cold_frac": cold_frac,
            "fat_extra": extra, "playoff": playoff}


def rating_breakdown(f: TeamFeatures, w: Weights, manual: float = 0.0) -> dict:
    s = factor_scores(f, w)
    form_pts = w.w_form * s["form"]
    top_pts = w.w_top * s["top"]
    over_pts = w.w_overperf * s["over"]
    cold_pts = -w.cold_penalty * s["cold_frac"]
    fat_pts = -min(w.fatigue_cap, s["fat_extra"] * w.fatigue_per_match)
    playoff_pts = w.w_playoff * s["playoff"]
    total = f.points + form_pts + top_pts + over_pts + cold_pts + fat_pts + manual
    return {
        "Team": f.name,
        "VRS #": f.rank,
        "VRS pts": round(f.points),
        "3-mo W-L": f"{f.w_recent}-{f.n_recent - f.w_recent}",
        "vs top 20": f"{f.w_top}-{f.n_top - f.w_top}",
        "Days idle": f.days_since_last if f.days_since_last is not None else "-",
        f"Last {w.fatigue_window}d": f.matches_window,
        "Late-event matches": f.n_late,
        "Form": round(form_pts, 1),
        "Top 20": round(top_pts, 1),
        "Vs expected": round(over_pts, 1),
        "Cold": round(cold_pts, 1),
        "Fatigue": round(fat_pts, 1),
        "Manual": round(manual, 1),
        "Rating": round(total, 1),
        "Playoff dropoff": round(playoff_pts, 1),
        "Playoff rating": round(total + playoff_pts, 1),
    }


def series_prob(p, bo: int):
    if bo == 1:
        return p
    if bo == 3:
        return p * p * (3 - 2 * p)
    if bo == 5:
        return p ** 3 * (10 - 15 * p + 6 * p * p)
    raise ValueError(f"Unsupported best-of {bo}")


def map_prob_matrix(ratings: np.ndarray, scale: float) -> np.ndarray:
    diff = ratings[None, :] - ratings[:, None]
    return 1.0 / (1.0 + np.power(10.0, diff / scale))
