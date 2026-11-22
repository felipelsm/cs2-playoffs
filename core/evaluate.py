"""
Accuracy of predictions for past tournaments.

Two levels:

  Match level   For every match that was actually played, what probability did
                the model give the team that won? (pre-event ratings, the
                match's real best-of, playoff dropoff in playoff matches)
                  accuracy   share of matches the favorite won
                  Brier      average of (1 - p(winner))^2      coin flip = 0.25
                  log-loss   average of -ln p(winner)           coin flip = 0.693
                Match score = 100 x (1 - Brier / 0.25): 0 = coin flip, 100 = perfect.

  Placement     How well the Monte Carlo's expected placements line up with the
                real final placements.
                  Spearman rank correlation (1 = perfect order, 0 = random)
                  mean absolute error in places
                  probability given to the real champion
                Placement score = 100 x Spearman.

Quality score = average of the scores available for that event.
Everything is also computed for "VRS points only" so you can see whether
the extra factors help.
"""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import hltv
from .data_vrs import VRSData, Team, snapshot_for
from .model import Weights, series_prob
from .tournaments import place_bounds, place_mid


# =============================================================================
@dataclass
class Actual:
    name: str
    start: str
    end: str
    matches: list = field(default_factory=list)      # ResultMatch with VRS names
    placements: dict = field(default_factory=dict)   # VRS name -> '3-4'
    unmatched: list = field(default_factory=list)    # HLTV names not found in VRS
    event_id: int = 0


def map_actual(details: hltv.EventDetails, results: list, data: VRSData) -> tuple[Actual, list[str]]:
    """Translate HLTV names into the VRS snapshot's names. Returns (actual, field in VRS order)."""
    names_hltv = [n for n, _ in details.teams]
    for r in results:
        for n in (r.team1, r.team2):
            if n not in names_hltv:
                names_hltv.append(n)
    vrs_names = [t.name for t in data.ranked_teams()]
    mp = hltv.match_to_vrs(names_hltv, vrs_names)
    unmatched = [h for h, v in mp.items() if not v]
    # unknown teams get a placeholder at the bottom of the standings
    for h in unmatched:
        t = Team(name=h, rank=999, points=data.min_points, roster="", details_path="", loaded=True)
        data.by_name[h] = t
        mp[h] = h
    field_hltv = [n for n, _ in details.teams] or names_hltv
    field_names = list(dict.fromkeys(mp[n] for n in field_hltv if mp.get(n)))
    field_names.sort(key=lambda n: data.by_name[n].rank)
    matches = []
    for r in results:
        a, b, w = mp.get(r.team1), mp.get(r.team2), mp.get(r.winner)
        if a and b and w:
            matches.append(hltv.ResultMatch(date=r.date, team1=a, team2=b, winner=w, score1=r.score1,
                                            score2=r.score2, bo=r.bo, match_id=r.match_id, unix=r.unix))
    placements = {mp[n]: p for n, p in details.placements.items() if mp.get(n)}
    return Actual(name=details.name, start=details.start, end=details.end, matches=matches,
                  placements=placements, unmatched=unmatched, event_id=details.id), field_names


def guess_format(n_teams: int, actual: Actual) -> dict | None:
    """Pick the supported format whose match count is closest to what was played."""
    n_m = len(actual.matches)
    has_winner = any(p == "1" for p in actual.placements.values())
    cands = []
    if n_teams % 2 == 0 and n_teams >= 8:
        swiss = 2 * n_teams + 1 if n_teams == 16 else int(n_teams * 2.06)
        adv = n_teams // 2
        cands.append(({"fmt": "Swiss + playoffs", "playoffs": True}, swiss + adv - 1))
        cands.append(({"fmt": "Swiss + playoffs", "playoffs": False}, swiss))
    if n_teams in (4, 8, 16, 32):
        g = n_teams // 4
        cands.append(({"fmt": "GSL groups + playoffs"}, 5 * g + (n_teams // 2 - 1 if n_teams >= 8 else 0)))
        cands.append(({"fmt": "Single elimination"}, n_teams - 1))
    if 3 <= n_teams <= 8:
        cands.append(({"fmt": "Round robin"}, n_teams * (n_teams - 1) // 2))
    if not cands or not n_m:
        return None
    best, expected = min(cands, key=lambda c: abs(c[1] - n_m))
    if abs(expected - n_m) > max(3, 0.12 * expected):
        return None
    if best["fmt"] == "Swiss + playoffs":
        first = actual.matches[: n_teams // 2]
        best["bo_mode"] = "bo3" if first and all(m.bo == 3 for m in first) else (
            "bo1" if all(m.bo == 1 for m in actual.matches[: 2 * n_teams]) else "valve")
        if not has_winner:
            best["playoffs"] = False
    return best


def n_playoff_matches(cfg) -> int:
    if cfg.fmt == "Swiss + playoffs" and cfg.playoffs:
        return len(cfg.teams) // 2 - 1
    if cfg.fmt == "GSL groups + playoffs" and len(cfg.teams) >= 8:
        return len(cfg.teams) // 2 - 1
    if cfg.fmt == "Single elimination":
        return len(cfg.teams) - 1
    if cfg.fmt.startswith("Valve Major"):
        return 7
    return 0


# =============================================================================
def _series_from_ratings(ra, rb, bo, scale, temp):
    p = 1.0 / (1.0 + 10.0 ** ((rb - ra) / max(1e-6, scale * temp)))
    return float(series_prob(p, bo))


def match_table(session, actual: Actual) -> pd.DataFrame:
    """Per-match predicted probability for the real winner (model and VRS-only)."""
    names = set(session.names)
    ms = [m for m in actual.matches if m.team1 in names and m.team2 in names]
    n_po = n_playoff_matches(session.cfg)
    w = session.weights
    rows = []
    for i, m in enumerate(ms):
        playoff = i >= len(ms) - n_po
        stage = "Playoffs" if playoff else None
        loser = m.team2 if m.winner == m.team1 else m.team1
        bo = m.bo if m.bo in (1, 3, 5) else 3
        p = session.win_prob(m.winner, loser, bo, stage)
        temp = w.bo_temp()[bo] * (w.temp_playoffs if playoff else 1.0)
        pv = _series_from_ratings(session.breakdown[m.winner]["VRS pts"], session.breakdown[loser]["VRS pts"],
                                  bo, w.scale, temp)
        rows.append({"Date": m.date, "Match": f"{m.team1} vs {m.team2}", "Bo": bo,
                     "Phase": "Playoffs" if playoff else "Groups", "Winner": m.winner,
                     "Model p(winner)": p, "VRS-only p(winner)": pv,
                     "Favorite won": "yes" if p > 0.5 else ("coin flip" if p == 0.5 else "no")})
    return pd.DataFrame(rows)


def match_metrics(df: pd.DataFrame, col: str) -> dict:
    if df.empty:
        return {}
    p = df[col].clip(1e-6, 1 - 1e-6).to_numpy()
    acc = float(np.mean(np.where(p > 0.5, 1.0, np.where(p == 0.5, 0.5, 0.0))))
    brier = float(np.mean((1 - p) ** 2))
    ll = float(np.mean(-np.log(p)))
    return {"matches": len(p), "accuracy": acc, "brier": brier, "logloss": ll,
            "match_score": 100 * (1 - brier / 0.25)}


def _ranks(x):
    return pd.Series(x).rank(method="average").to_numpy()


def placement_table(mc_result, actual: Actual) -> pd.DataFrame:
    if mc_result is None or not actual.placements:
        return pd.DataFrame()
    pl = mc_result.placement
    labs = [c for c in pl.columns if c not in ("Team", "Expected place")]
    rows = []
    for _, r in pl.iterrows():
        act = actual.placements.get(r["Team"])
        if not act:
            continue
        lo, hi = place_bounds(act)
        # chance the model gave to the real placement (overlap-weighted)
        p_act = 0.0
        for lab in labs:
            l2, h2 = place_bounds(lab)
            ov = max(0, min(hi, h2) - max(lo, l2) + 1)
            if ov:
                p_act += float(r[lab]) * ov / (h2 - l2 + 1)
        rows.append({"Team": r["Team"], "Expected place": float(r["Expected place"]),
                     "Actual place": act, "Actual (mid)": (lo + hi) / 2,
                     "Error (places)": abs(float(r["Expected place"]) - (lo + hi) / 2),
                     "Model chance of actual place": p_act,
                     "Model chance to win": float(r[labs[0]]) if labs and labs[0] == "1" else float("nan")})
    df = pd.DataFrame(rows)
    return df.sort_values("Actual (mid)").reset_index(drop=True) if not df.empty else df


def placement_metrics(df: pd.DataFrame) -> dict:
    if df.empty or len(df) < 3:
        return {}
    rho = float(np.corrcoef(_ranks(df["Expected place"]), _ranks(df["Actual (mid)"]))[0, 1])
    if math.isnan(rho):
        rho = 0.0
    out = {"teams": len(df), "spearman": rho, "mae_places": float(df["Error (places)"].mean()),
           "placement_score": 100 * rho}
    champ = df[df["Actual place"] == "1"]
    if not champ.empty and not math.isnan(champ.iloc[0]["Model chance to win"]):
        c = champ.iloc[0]
        out["champion"] = c["Team"]
        out["champion_prob"] = float(c["Model chance to win"])
        out["champion_pred_rank"] = int((df["Model chance to win"] > c["Model chance to win"]).sum() + 1)
    return out


def quality(mm: dict, pm: dict) -> float | None:
    parts = [x for x in (mm.get("match_score"), pm.get("placement_score")) if x is not None]
    return float(np.mean(parts)) if parts else None


@dataclass
class EventEval:
    name: str
    matches: pd.DataFrame
    placements: pd.DataFrame
    model: dict
    vrs_only: dict
    place: dict
    quality: float | None
    fmt: str = ""
    notes: list = field(default_factory=list)


def evaluate(session, mc_result, actual: Actual) -> EventEval:
    mt = match_table(session, actual)
    pt = placement_table(mc_result, actual)
    mm = match_metrics(mt, "Model p(winner)")
    vm = match_metrics(mt, "VRS-only p(winner)")
    pm = placement_metrics(pt)
    notes = []
    if actual.unmatched:
        notes.append("Not in VRS (rated at the bottom of the standings): " + ", ".join(actual.unmatched))
    return EventEval(name=actual.name, matches=mt, placements=pt, model=mm, vrs_only=vm, place=pm,
                     quality=quality(mm, pm), fmt=session.cfg.fmt, notes=notes)


# =============================================================================
# Backtest over many past events
# =============================================================================
def prepare_past_session(session_cls, weights: Weights, event: hltv.Event, progress=None):
    """Fetch an event's teams/results, load the VRS snapshot from before it, build a Session."""
    from .session import TournamentConfig   # avoid import cycle

    say = progress or (lambda *_: None)
    say(f"{event.name}: reading HLTV event page")
    det = hltv.event_details(event)
    say(f"{event.name}: reading results")
    res = hltv.event_results(event)
    start = det.start or event.start or (res[0].date if res else "")
    if not start:
        raise RuntimeError("Couldn't tell when this event started.")
    snap = snapshot_for(dt.date.fromisoformat(start) - dt.timedelta(days=1))
    data = VRSData.load(snap)
    actual, field_names = map_actual(det, res, data)
    s = session_cls()
    s.live_data = s.data = data
    s.weights = Weights.from_dict(weights.as_dict())
    s.auto_weights = weights
    fmt = guess_format(len(field_names), actual)
    cfg = TournamentConfig(name=actual.name, fmt=(fmt or {}).get("fmt", "Round robin"), teams=field_names)
    for k, v in (fmt or {}).items():
        if k != "fmt":
            setattr(cfg, k, v)
    s.set_config(cfg)
    s.actual = actual
    s.format_known = fmt is not None
    say(f"{event.name}: match histories (VRS {data.date})")
    s.load_team_histories()
    s.ref_date = data.date
    s.recompute()
    return s


def backtest(session_cls, weights: Weights, events: list, n_sims: int = 2000, progress=None):
    from .tournaments import run_monte_carlo

    say = progress or (lambda *_: None)
    rows, all_matches, evals = [], [], []
    for i, ev in enumerate(events):
        say(f"[{i + 1}/{len(events)}] {ev.name}")
        try:
            s = prepare_past_session(session_cls, weights, ev,
                                     progress=lambda m, i=i: say(f"[{i + 1}/{len(events)}] {m}"))
        except Exception as e:  # noqa: BLE001
            rows.append({"Event": ev.name, "End": ev.end, "Status": f"skipped: {e}"})
            continue
        mc = None
        if s.format_known and s.cfg.valid()[0]:
            s.picks = {}
            mc = run_monte_carlo(**s.mc_args(n_sims, lock_picks=False))
        e = evaluate(s, mc, s.actual)
        evals.append(e)
        if not e.matches.empty:
            m = e.matches.copy()
            m["Event"] = ev.name
            all_matches.append(m)
        rows.append({
            "Event": ev.name, "End": s.actual.end or ev.end, "Teams": len(s.names),
            "Format": s.cfg.fmt if s.format_known else "unknown (matches only)",
            "Matches": e.model.get("matches", 0),
            "Accuracy": e.model.get("accuracy"), "Brier": e.model.get("brier"),
            "VRS-only Brier": e.vrs_only.get("brier"),
            "Spearman": e.place.get("spearman"), "Champion": e.place.get("champion", ""),
            "Champion odds": e.place.get("champion_prob"),
            "Quality": e.quality, "Status": "ok",
        })
    per_event = pd.DataFrame(rows)
    pooled = pd.concat(all_matches) if all_matches else pd.DataFrame()
    mm = match_metrics(pooled, "Model p(winner)") if not pooled.empty else {}
    vm = match_metrics(pooled, "VRS-only p(winner)") if not pooled.empty else {}
    sp = [e.place["spearman"] for e in evals if "spearman" in e.place]
    cp = [e.place["champion_prob"] for e in evals if "champion_prob" in e.place]
    summary = {
        "events": len(evals), "matches": mm.get("matches", 0),
        "accuracy": mm.get("accuracy"), "brier": mm.get("brier"), "logloss": mm.get("logloss"),
        "match_score": mm.get("match_score"),
        "vrs_brier": vm.get("brier"), "vrs_match_score": vm.get("match_score"), "vrs_accuracy": vm.get("accuracy"),
        "spearman": float(np.mean(sp)) if sp else None,
        "placement_score": 100 * float(np.mean(sp)) if sp else None,
        "champion_prob": float(np.mean(cp)) if cp else None,
    }
    parts = [x for x in (summary["match_score"], summary["placement_score"]) if x is not None]
    summary["quality"] = float(np.mean(parts)) if parts else None
    return per_event, pooled, summary
