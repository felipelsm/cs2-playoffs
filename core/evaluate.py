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
from .data_vrs import VRSData, Team, snapshot_for, list_snapshot_dates, load_invitation, seeding_snapshot_for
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
# =============================================================================
# Reconstructing how a past event was actually structured and seeded
# =============================================================================
def _when(m) -> tuple:
    return (m.unix or 0, m.date)


def split_major(actual: Actual, field_names: list[str]):
    """
    Split a 32-team Valve Major into its stages using the real schedule:
    teams are ordered by their first match (Stage 1 teams play first, then the
    Stage 2 invites join, then the Stage 3 invites). Returns None if it doesn't fit.
    """
    ms = sorted(actual.matches, key=_when)
    first: dict[str, tuple] = {}
    for m in ms:
        for t in (m.team1, m.team2):
            first.setdefault(t, _when(m))
    teams = [t for t in field_names if t in first]
    if len(teams) != 32 or len(ms) < 90:
        return None
    order = sorted(teams, key=lambda t: first[t])
    s1, s2, s3 = order[:16], order[16:24], order[24:32]
    t2, t3 = min(first[t] for t in s2), min(first[t] for t in s3)
    st1 = [m for m in ms if _when(m) < t2]
    st2 = [m for m in ms if t2 <= _when(m) < t3]
    rest = [m for m in ms if _when(m) >= t3]
    st3, po = rest[:-7], rest[-7:]
    return {"s1": s1, "s2": s2, "s3": s3, "matches": (st1, st2, st3, po)}


def round1_pairs(stage_matches, n: int) -> list[tuple[str, str]]:
    seen, pairs = set(), []
    for m in stage_matches:
        if m.team1 in seen or m.team2 in seen:
            continue
        pairs.append((m.team1, m.team2))
        seen.update((m.team1, m.team2))
        if len(pairs) == n // 2:
            break
    return pairs


def align_to_round1(seeded: list[str], pairs: list[tuple[str, str]]) -> list[str]:
    """
    Reorder seeds so round 1 (seed i vs seed i + n/2) reproduces the real pairings,
    keeping the ranking order as close as possible.
    """
    n = len(seeded)
    pos = {t: i for i, t in enumerate(seeded)}
    pairs = [p for p in pairs if p[0] in pos and p[1] in pos]
    if len(pairs) != n // 2 or len({t for p in pairs for t in p}) != n:
        return seeded
    ordered = sorted(pairs, key=lambda p: min(pos[p[0]], pos[p[1]]))
    tops = [min(p, key=lambda t: pos[t]) for p in ordered]
    bottoms = [max(p, key=lambda t: pos[t]) for p in ordered]
    return tops + bottoms


def detect_bo_rule(stage_matches, n: int = 16) -> str:
    """Valve (Bo3 only for advance/elim), Cologne-style (rounds 1-2 Bo1, rest Bo3), all Bo1 or all Bo3."""
    if not stage_matches:
        return "valve"
    half = n // 2
    r1 = stage_matches[:half]
    r3 = stage_matches[2 * half:3 * half]
    if r1 and all(m.bo == 3 for m in r1):
        return "bo3"
    if all(m.bo == 1 for m in stage_matches):
        return "bo1"
    if len(r3) == half and all(m.bo == 3 for m in r3):
        return "r12bo1"
    return "valve"


def choose_seeding(start: dt.date, teams: list[str], pairs: list[tuple[str, str]]) -> VRSData | None:
    """
    Valve seeds with the invitation standings from ~2 weeks before the event.
    When the real round-1 pairings are known, pick the snapshot that reproduces them.
    """
    try:
        default_key = seeding_snapshot_for(start)
    except Exception:  # noqa: BLE001
        return None
    cands = [d for d in list_snapshot_dates(30)
             if dt.date.fromisoformat(d.replace("_", "-")) <= start
             and (start - dt.date.fromisoformat(d.replace("_", "-"))).days <= 120]
    actual = {frozenset(p) for p in pairs}
    best, best_score = None, -1
    for key in sorted(cands, key=lambda k: (k != default_key, k), reverse=False):
        inv = load_invitation(key)
        rk = lambda t, inv=inv: inv.get(t).rank if inv.get(t) else 10**6  # noqa: E731
        order = sorted(teams, key=rk)
        h = len(order) // 2
        score = len({frozenset((order[i], order[i + h])) for i in range(h)} & actual) if actual else 0
        if score > best_score:
            best, best_score = inv, score
        if actual and score == len(actual):
            break
    return best


def prepare_past_session(session_cls, weights: Weights, event: hltv.Event, progress=None,
                         fit_seeds: bool = True):
    """Fetch an event's teams/results, load the VRS snapshot from before it, rebuild its real structure."""
    from .session import TournamentConfig   # avoid import cycle

    say = progress or (lambda *_: None)
    say(f"{event.name}: reading HLTV event page")
    det = hltv.event_details(event)
    say(f"{event.name}: reading results")
    res = hltv.event_results(event)
    start = det.start or event.start or (res[0].date if res else "")
    if not start:
        raise RuntimeError("Couldn't tell when this event started.")
    start_d = dt.date.fromisoformat(start)
    # ratings: latest snapshot before the event (no peeking)
    data = VRSData.load(snapshot_for(start_d - dt.timedelta(days=1)))
    actual, field_names = map_actual(det, res, data)
    s = session_cls()
    s.live_data = s.data = data
    s.weights = Weights.from_dict(weights.as_dict())
    s.auto_weights = weights
    ms = sorted(actual.matches, key=_when)

    major = split_major(actual, field_names) if (len(field_names) >= 32 or "major" in actual.name.lower()) else None
    if major:
        st1, st2, st3, po = major["matches"]
        pairs = round1_pairs(st1, 16)
        say(f"{event.name}: finding Valve's seeding")
        s.seed_data = choose_seeding(start_d, major["s1"], pairs)
        s1 = align_to_round1(s._seed_sort(major["s1"]), pairs)
        cfg = TournamentConfig(
            name=actual.name, fmt="Valve Major (32 teams)", start=start,
            stage1=s1, stage2=s._seed_sort(major["s2"]), stage3=s._seed_sort(major["s3"]),
            major_bo=(detect_bo_rule(st1), detect_bo_rule(st2), detect_bo_rule(st3)),
            final_bo=po[-1].bo if po and po[-1].bo in (3, 5) else 3,
            seed_snapshot=s.seed_data.date_key if s.seed_data else "")
        fmt_ok = True
    else:
        fmt = guess_format(len(field_names), actual)
        pairs = round1_pairs(ms, len(field_names))
        s.seed_data = choose_seeding(start_d, field_names, pairs)
        teams = s._seed_sort(field_names)
        if fmt and fmt.get("fmt") == "Swiss + playoffs":
            teams = align_to_round1(teams, pairs)
            fmt["bo_mode"] = detect_bo_rule(ms[: 2 * len(teams) + 1], len(teams))
        cfg = TournamentConfig(name=actual.name, fmt=(fmt or {}).get("fmt", "Round robin"), teams=teams,
                               start=start, seed_snapshot=s.seed_data.date_key if s.seed_data else "")
        for k, v in (fmt or {}).items():
            if k != "fmt":
                setattr(cfg, k, v)
        if fmt and fmt.get("fmt") == "Single elimination" and ms:
            cfg.bo = ms[0].bo if ms[0].bo in (1, 3) else 3
            cfg.final_bo = ms[-1].bo if ms[-1].bo in (3, 5) else 3
        fmt_ok = fmt is not None
    s.set_config(cfg)
    s.actual = actual
    s.format_known = fmt_ok
    say(f"{event.name}: match histories (VRS {data.date})")
    s.load_team_histories()
    s.ref_date = data.date
    s.recompute()
    if fmt_ok and fit_seeds:
        say(f"{event.name}: matching seeds to the real pairings")
        s.seed_fit = fit_seeding(s, progress=say)
    return s


def field_strength(s, top: int = 50) -> float:
    """Share of the event's teams ranked inside the VRS top `top` at the event's snapshot."""
    names = s.names
    if not names:
        return 0.0
    good = sum(1 for n in names if s.data.get(n) and s.data.get(n).rank <= top)
    return good / len(names)


def backtest(session_cls, weights: Weights, events: list, n_sims: int = 2000, progress=None, runner=None):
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
        if field_strength(s) < 0.5:
            rows.append({"Event": ev.name, "End": ev.end, "Status": "skipped: most teams are outside the VRS top 50"})
            continue
        mc = None
        if s.format_known and s.cfg.valid()[0]:
            say(f"[{i + 1}/{len(events)}] {ev.name}: simulating {n_sims:,} times")
            s.picks = {}
            a = s.mc_args(n_sims, lock_picks=False)
            mc = runner(a) if runner else run_monte_carlo(**a)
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
    say(f"[{len(events)}/{len(events)}] done")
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


# =============================================================================
# Seed fitting: find the seed order that reproduces the real pairings
# =============================================================================
def _seed_lists(cfg) -> list[str]:
    return ["stage1", "stage2", "stage3"] if cfg.fmt.startswith("Valve Major") else ["teams"]


def _replay_score(s) -> int:
    """How many real matches the app's own pairings reproduce, round by round."""
    s.picks = {}
    return s.fill_actual()


def _fit_swiss_stages(s, progress=None) -> bool:
    """Fit Swiss seed orders stage by stage. Returns True if this format was handled."""
    from . import seedfit

    say = progress or (lambda *_: None)
    cfg = s.cfg
    ms = sorted(s.actual.matches, key=_when)
    if cfg.fmt == "Swiss + playoffs":
        n_sw = len(ms) - n_playoff_matches(cfg)
        hist = seedfit.SwissHistory(ms[:n_sw], cfg.teams)
        say("Matching seeds to the real Swiss pairings…")
        cfg.teams, got, tot = seedfit.fit_swiss_order(cfg.teams, hist, cfg.pairing)
        say(f"Seeds fitted: {got}/{tot} Swiss matches explained")
        return True
    if cfg.fmt.startswith("Valve Major"):
        major = split_major(s.actual, s.names)
        if not major:
            return False
        st1, st2, st3, _ = major["matches"]
        say("Matching Stage 1 seeds to the real pairings…")
        h1 = seedfit.SwissHistory(st1, cfg.stage1)
        cfg.stage1, g1, t1 = seedfit.fit_swiss_order(cfg.stage1, h1)
        a1 = h1.advancers(cfg.stage1)
        say("Matching Stage 2 seeds…")
        h2 = seedfit.SwissHistory(st2, cfg.stage2 + a1)
        o2, g2, t2 = seedfit.fit_swiss_order(cfg.stage2 + a1, h2, top_only=True)
        cfg.stage2 = o2[:8]
        a2 = h2.advancers(o2)
        say("Matching Stage 3 seeds…")
        h3 = seedfit.SwissHistory(st3, cfg.stage3 + a2)
        o3, g3, t3 = seedfit.fit_swiss_order(cfg.stage3 + a2, h3, top_only=True)
        cfg.stage3 = o3[:8]
        say(f"Seeds fitted: Stage 1 {g1}/{t1}, Stage 2 {g2}/{t2}, Stage 3 {g3}/{t3}")
        return True
    return False


def fit_seeding(s, progress=None, max_passes: int = 8) -> tuple[int, int]:
    """
    Hill-climb over seed orders (starting from the VRS order) until the bracket
    reproduces as many real matches as possible. Organizers often seed from
    things the VRS doesn't show (e.g. Stage 3 advancers are seeded by their
    Stage 2 results), so the real later-round pairings are the ground truth.
    Moves: swap two seeds, or swap two seeds together with their round-1 opponents
    (keeps round 1 intact while reordering pairs). Returns (reproduced, total).
    """
    if not s.actual or not s.actual.matches:
        return 0, 0
    total = len(s.actual.matches)
    # Swiss stages: annealing search that keeps the real round 1 intact (see seedfit.py)
    try:
        if _fit_swiss_stages(s, progress):
            got = _replay_score(s)
            s.picks = {}          # leave the bracket empty; "Actual results" fills it on request
            return got, total
    except Exception:  # noqa: BLE001  fall back to the simple hill climb below
        pass
    keys = _seed_lists(s.cfg)
    best = _replay_score(s)
    if best >= total:
        return best, total

    def opponents():
        s.picks = {}
        matches, *_ = s.walk()
        first = matches[0]["stage"] if matches else None
        opp = {}
        for m in matches:
            if m["stage"] == first and m["round"] == 1:
                opp[m["a"]], opp[m["b"]] = m["b"], m["a"]
        return opp

    for p in range(max_passes):
        improved = False
        opp = opponents()
        for key in keys:
            lst = getattr(s.cfg, key)
            n = len(lst)
            pos = {t: i for i, t in enumerate(lst)}
            moves = []
            for i in range(n):
                for j in range(i + 1, n):
                    moves.append(((i, j),))
                    a, b = opp.get(lst[i]), opp.get(lst[j])
                    if a in pos and b in pos and len({i, j, pos[a], pos[b]}) == 4:
                        moves.append(((i, j), (pos[a], pos[b])))
            for mv in moves:
                trial = list(lst)
                for x, y in mv:
                    trial[x], trial[y] = trial[y], trial[x]
                setattr(s.cfg, key, trial)
                sc = _replay_score(s)
                if sc > best:
                    best, lst, improved = sc, trial, True
                    pos = {t: i for i, t in enumerate(lst)}
                    if progress:
                        progress(f"Fitting seeds to the real pairings: {best}/{total} matches reproduced")
                    if best >= total:
                        s.picks = {}
                        return best, total
                else:
                    setattr(s.cfg, key, lst)
            setattr(s.cfg, key, lst)
        if not improved:
            break
    s.picks = {}
    return best, total
