"""
Session: everything the GUI needs, in one object.

  load()            VRS standings + auto-calibrated weights
  set_tournament()  format + teams (+ options)
  prepare_teams()   download histories, top up with HLTV results after the snapshot
  recompute()       features -> ratings -> playoff bonus
  walk()            manual-pick replay (matches so far, pending round)
  run_mc()          Monte Carlo with picks locked
"""
from __future__ import annotations

import datetime as dt
import random
from dataclasses import dataclass, field

import numpy as np

from . import hltv
from .calibrate import auto_weights
from .data_vrs import VRSData, Match, compute_features, TeamFeatures, load_invitation, seeding_snapshot_for
from .formats import Ctx, snake_groups
from .model import Weights, rating_breakdown
from .presets import PRESETS
from .tournaments import (
    ValveMajor, SwissEvent, GSLEvent, BracketEvent, RoundRobinEvent, run_monte_carlo,
    manual_walk, MCResult,
)

FORMATS = [
    "Valve Major (32 teams)",
    "Swiss + playoffs",
    "GSL groups + playoffs",
    "Single elimination",
    "Round robin",
]
PLAYOFF_STAGES = ("Playoffs", "Bracket")


def stages_for(fmt: str, playoffs: bool = True) -> list[str]:
    return {
        "Valve Major (32 teams)": ["Stage 1", "Stage 2", "Stage 3", "Playoffs"],
        "Swiss + playoffs": ["Swiss", "Playoffs"] if playoffs else ["Swiss"],
        "GSL groups + playoffs": ["Groups", "Playoffs"],
        "Single elimination": ["Bracket"],
        "Round robin": ["Round robin"],
    }[fmt]


@dataclass
class TournamentConfig:
    name: str = "Custom"
    fmt: str = FORMATS[0]
    stage1: list[str] = field(default_factory=list)   # Major only
    stage2: list[str] = field(default_factory=list)
    stage3: list[str] = field(default_factory=list)
    teams: list[str] = field(default_factory=list)    # other formats, in seed order
    wins: int = 3
    bo_mode: str = "valve"
    pairing: str = "valve"
    playoffs: bool = True
    bo: int = 3
    final_bo: int = 3
    advance: int = 2
    hltv_ids: dict = field(default_factory=dict)       # VRS name -> HLTV team id
    major_bo: tuple = ("valve", "valve", "valve")     # Bo rule for Major stages 1-3
    start: str = ""                                    # event start (YYYY-MM-DD), for seeding
    seed_snapshot: str = ""                            # VRS snapshot used for seeding

    def all_teams(self) -> list[str]:
        if self.fmt.startswith("Valve Major"):
            return list(dict.fromkeys(self.stage1 + self.stage2 + self.stage3))
        return list(self.teams)

    def valid(self) -> tuple[bool, str]:
        n = len(self.all_teams())
        if self.fmt.startswith("Valve Major"):
            ok = len(self.stage1) == 16 and len(self.stage2) == 8 and len(self.stage3) == 8 and n == 32
            return ok, "A Major needs 16 Stage 1 teams and 8 invites each for Stage 2 and Stage 3."
        if self.fmt == "Swiss + playoffs":
            return (n >= 4 and n % 2 == 0), "Swiss needs an even number of teams (16 is standard)."
        if self.fmt == "GSL groups + playoffs":
            return n in (4, 8, 16, 32), "GSL needs 4, 8, 16 or 32 teams."
        if self.fmt == "Single elimination":
            return n in (2, 4, 8, 16, 32), "A bracket needs 2, 4, 8, 16 or 32 teams."
        return n >= 3, "Round robin needs at least 3 teams."


class Session:
    def __init__(self):
        self.data: VRSData | None = None
        self.weights = Weights()
        self.auto_weights = Weights()
        self.cfg = TournamentConfig()
        self.features: dict[str, TeamFeatures] = {}
        self.manual: dict[str, float] = {}
        self.breakdown: dict[str, dict] = {}
        self.pair_rules_named: list[dict] = []       # [{a, b, temp, winner}]
        self.team_temp: dict[str, float] = {}         # team -> chaos multiplier for its matches
        self.picks: dict = {}                         # (stage, rnd, frozenset(names)) -> winner name
        self.ref_date: dt.date | None = None
        self.hltv_status = "not used"
        self.last_result: MCResult | None = None
        self.live_data: VRSData | None = None
        self.actual = None            # evaluate.Actual for past events
        self.format_known = True
        self.seed_data: VRSData | None = None   # Valve invitation standings used for seeding

    # ------------------------------------------------------------------ load
    def load(self, progress=None):
        self.data = self.live_data = VRSData.load()
        try:
            w = auto_weights(progress=(lambda d, t: progress((d, t))) if progress else None)
        except Exception as e:  # noqa: BLE001
            w = Weights()
            w.calib_note = f"Auto-calibration failed ({e}); using defaults."
        from . import store
        self.auto_weights = store.with_defaults(w)
        self.weights = Weights.from_dict(self.auto_weights.as_dict())

    def team_names(self) -> list[str]:
        return [t.name for t in self.data.ranked_teams()] if self.data else []

    # ------------------------------------------------------------ tournament
    def set_preset(self, name: str):
        p = PRESETS[name]
        known = set(self.team_names())
        cfg = TournamentConfig(name=name, fmt=p["format"], start=p.get("start", ""),
                               major_bo=tuple(p.get("major_bo", ("valve",) * 3)),
                               final_bo=p.get("final_bo", 3))
        self.use_seeding_for(cfg.start)
        cfg.seed_snapshot = self.seed_data.date_key if self.seed_data else ""
        for k in ("stage1", "stage2", "stage3", "teams"):
            setattr(cfg, k, self._seed_sort([n for n in p.get(k, []) if n in known]))
        self.set_config(cfg)

    def use_seeding_for(self, start: str | None):
        """Seed with Valve's invitation standings from ~2 weeks before the event (Valve's pre-event seeding)."""
        self.seed_data = None
        if not start:
            return
        try:
            self.seed_data = load_invitation(seeding_snapshot_for(dt.date.fromisoformat(start)))
        except Exception:  # noqa: BLE001  (offline etc. -> live ranks)
            self.seed_data = None

    def set_config(self, cfg: TournamentConfig):
        self.cfg = cfg
        self.picks = {}
        self.last_result = None

    def seed_rank_of(self, name: str) -> int:
        for src in (self.seed_data, self.data):
            t = src.get(name) if src else None
            if t:
                return t.rank
        return 10**6

    def _seed_sort(self, names: list[str]) -> list[str]:
        return sorted(names, key=self.seed_rank_of)

    # -------------------------------------------------------- team data
    def load_team_histories(self, progress=None):
        """Worker-safe: downloads VRS match lists for the tournament's teams."""
        teams = [self.data.get(n) for n in self.cfg.all_teams() if self.data.get(n)]
        self.data.load_histories(teams, progress=lambda d, t: progress and progress(f"Match history {d}/{t}"))

    def fetch_hltv(self, names: list[str], hltv_ids: dict, progress=None) -> tuple[dict, str]:
        """
        Worker-safe (no session mutation): HLTV results after the VRS snapshot.
        Returns ({team: [Match]}, status text).
        """
        since = self.data.date.isoformat()
        vrs_names = self.team_names()
        out, ids = {}, dict(hltv_ids)
        for i, name in enumerate(names):
            if progress:
                progress(f"HLTV results {i + 1}/{len(names)}")
            try:
                tid = ids.get(name) or hltv.find_team_id(name)
                if not tid:
                    continue
                ids[name] = tid
                res = hltv.team_results(tid, name, since)
            except hltv.HLTVError as e:
                return out, f"HLTV unavailable ({e}). Using VRS data up to {since}."
            except Exception:  # noqa: BLE001  layout changes etc.
                continue
            opp_map = hltv.match_to_vrs([r.opponent for r in res], vrs_names)
            out[name] = [Match(date=r.date, opponent=opp_map.get(r.opponent) or r.opponent, win=r.win,
                               source="hltv") for r in res]
        n_with = sum(1 for v in out.values() if v)
        status = (f"HLTV: results after {since} added for {n_with}/{len(names)} teams."
                  if out else f"HLTV: nothing found; using VRS data up to {since}.")
        return {"matches": out, "ids": ids}, status

    def apply_hltv(self, payload: dict, status: str):
        """Main thread: attach HLTV matches, move the reference date to today."""
        self.hltv_status = status
        if not payload:
            return
        self.cfg.hltv_ids.update(payload.get("ids", {}))
        got = 0
        for name, ms in payload.get("matches", {}).items():
            t = self.data.get(name)
            if t is None:
                continue
            t.matches = [m for m in t.matches if m.source != "hltv"] + ms
            got += 1
        if got >= max(1, len(self.cfg.all_teams()) // 2):
            self.ref_date = dt.date.today()
        self.recompute()

    def recompute(self):
        w = self.weights
        ref = self.ref_date or (self.data.date if self.data else dt.date.today())
        self.features = {
            n: compute_features(self.data, self.data.get(n), ref, w.recent_days, w.top_n,
                                w.fatigue_window, w.late_days)
            for n in self.cfg.all_teams() if self.data.get(n)
        }
        self.breakdown = {n: rating_breakdown(f, w, self.manual.get(n, 0.0)) for n, f in self.features.items()}

    # ------------------------------------------------------------- engine
    @property
    def names(self) -> list[str]:
        return [n for n in self.cfg.all_teams() if n in self.breakdown]

    def _arrays(self):
        names = self.names
        idx = {n: i for i, n in enumerate(names)}
        R = np.array([self.breakdown[n]["Rating"] for n in names], dtype=float)
        bonus = [self.breakdown[n]["Playoff dropoff"] for n in names]
        return names, idx, R, {s: bonus for s in PLAYOFF_STAGES}

    def team_temps(self, names) -> list | None:
        if not any(abs(v - 1.0) > 1e-9 for v in self.team_temp.values()):
            return None
        return [float(self.team_temp.get(n, 1.0)) for n in names]

    def stage_temp(self) -> dict:
        return {s: self.weights.temp_playoffs for s in PLAYOFF_STAGES}

    def stages(self) -> list[str]:
        return stages_for(self.cfg.fmt, self.cfg.playoffs)

    def seed_rank(self) -> dict[str, int]:
        c = self.cfg
        order = (c.stage3 + c.stage2 + c.stage1) if c.fmt.startswith("Valve Major") else c.teams
        return {n: i for i, n in enumerate(order)}

    def build_event(self, idx):
        c = self.cfg
        ids = lambda lst: [idx[n] for n in lst if n in idx]  # noqa: E731  (lists are already in seed order)
        if c.fmt.startswith("Valve Major"):
            return ValveMajor(ids(c.stage1), ids(c.stage2), ids(c.stage3), final_bo=c.final_bo,
                              stage_bo=tuple(c.major_bo))
        if c.fmt == "Swiss + playoffs":
            return SwissEvent(ids(c.teams), wins=c.wins, bo_mode=c.bo_mode, pairing=c.pairing,
                              playoffs=c.playoffs, final_bo=c.final_bo)
        if c.fmt == "GSL groups + playoffs":
            return GSLEvent(ids(c.teams), 3, 3, playoffs=len(c.teams) >= 8, final_bo=c.final_bo)
        if c.fmt == "Single elimination":
            return BracketEvent(ids(c.teams), c.bo, c.final_bo)
        return RoundRobinEvent(ids(c.teams), c.bo, c.advance)

    def gsl_group_of(self) -> dict[str, str]:
        if self.cfg.fmt != "GSL groups + playoffs":
            return {}
        groups = snake_groups(self.cfg.teams, len(self.cfg.teams) // 4)
        return {n: chr(65 + gi) for gi, g in enumerate(groups) for n in g}

    def pair_rules(self, idx) -> dict:
        out = {}
        for r in self.pair_rules_named:
            a, b = r.get("a"), r.get("b")
            if a in idx and b in idx and a != b:
                win = idx[r["winner"]] if r.get("winner") in (a, b) else None
                temp = r.get("temp") or None
                if win is not None or temp:
                    out[frozenset((idx[a], idx[b]))] = (temp, win)
        return out

    def forced_ids(self, idx) -> dict:
        out = {}
        for (stg, rnd, pair), w in self.picks.items():
            if all(n in idx for n in pair) and w in idx:
                out[(stg, rnd, frozenset(idx[n] for n in pair))] = idx[w]
        return out

    # ------------------------------------------------------------- manual
    def walk(self):
        """Matches with names resolved + pool record; prunes stale picks."""
        names, idx, R, bonus = self._arrays()
        ev = self.build_event(idx)
        matches, done, place = manual_walk(ev, R, self.weights.scale, self.weights.bo_temp(),
                                           self.pair_rules(idx), self.forced_ids(idx),
                                           self.stage_temp(), bonus, self.team_temps(names))
        out, wl = [], {}
        for m in matches:
            a, b = names[m["a"]], names[m["b"]]
            key = (m["stage"], m["round"], frozenset((a, b)))
            rec = wl.setdefault((m["stage"], a), [0, 0])
            recb = wl.setdefault((m["stage"], b), [0, 0])
            item = {"key": key, "stage": m["stage"], "round": m["round"], "a": a, "b": b, "bo": m["bo"],
                    "p": float(m["p"]), "winner": names[m["winner"]] if m["winner"] is not None else None,
                    "by_rule": m["by_rule"], "pool": f"{rec[0]}-{rec[1]}",
                    "rank_a": self.breakdown[a]["VRS #"], "rank_b": self.breakdown[b]["VRS #"]}
            if m["winner"] is not None:
                w = names[m["winner"]]
                (rec if w == a else recb)[0] += 1
                (recb if w == a else rec)[1] += 1
            out.append(item)
        seen = {m["key"] for m in out}
        for k in [k for k in self.picks if k not in seen]:
            self.picks.pop(k)
        final = {names[t]: lab for t, lab in place.items()} if place else None
        records = {k: tuple(v) for k, v in wl.items()}
        return out, done, final, records

    def pick(self, key, winner: str | None):
        if winner is None:
            self.picks.pop(key, None)
        else:
            self.picks[key] = winner

    def fill_pending(self, mode: str) -> bool:
        matches, done, _, _ = self.walk()
        rng = random.Random()
        for m in matches:
            if m["winner"] is None:
                if mode == "fav":
                    w = m["a"] if m["p"] >= 0.5 else m["b"]
                else:
                    w = m["a"] if rng.random() < m["p"] else m["b"]
                self.picks[m["key"]] = w
        return done

    def fill_all(self, mode: str = "rand"):
        for _ in range(80):
            if self.fill_pending(mode):
                break
        self.walk()

    def expected_scores(self, stage: str) -> dict[str, float] | None:
        """
        How strong each team is expected to be in a stage, from the last Monte Carlo run
        (higher = better). Swiss/groups/round robin: expected wins in that stage (given the
        team plays it). Playoffs/bracket: minus the expected final placement.
        """
        res = self.last_result
        if res is None:
            return None
        if stage in ("Playoffs", "Bracket"):
            pl = res.placement
            return {r["Team"]: -float(r["Expected place"]) for _, r in pl.iterrows()}
        df = res.tables.get(stage)
        if df is None or df.empty:
            return None
        recs = [c for c in df.columns if "-" in c and c.replace("-", "").isdigit()]
        if not recs:
            return None
        out = {}
        for _, r in df.iterrows():
            tot = sum(float(r[c]) for c in recs)
            if tot > 0:
                out[r["Team"]] = sum(float(r[c]) * int(c.split("-")[0]) for c in recs) / tot
        return out

    def fill_stage_expected(self) -> tuple[int, str | None, bool]:
        """
        Pick every remaining match of the current stage so results follow the Monte Carlo's
        expectations. Returns (matches picked, stage, used_expectations).
        """
        stage, n, used = None, 0, True
        for _ in range(100):
            matches, done, _, _ = self.walk()
            pending = [m for m in matches if m["winner"] is None]
            if done or not pending:
                break
            if stage is None:
                stage = pending[0]["stage"]
                score = self.expected_scores(stage)
                used = bool(score)
                score = score or {}
                place = self.expected_scores("Playoffs") or {}      # tiebreak: overall expected placing
            if pending[0]["stage"] != stage:
                break                                          # this stage is finished
            for m in pending:
                if m["stage"] != stage:
                    continue
                a, b = m["a"], m["b"]
                ka = (score.get(a), place.get(a))
                kb = (score.get(b), place.get(b))
                if ka[0] is not None and kb[0] is not None and abs(ka[0] - kb[0]) > 1e-9:
                    w = a if ka[0] > kb[0] else b
                elif ka[1] is not None and kb[1] is not None and ka[1] != kb[1]:
                    w = a if ka[1] > kb[1] else b
                else:
                    w = a if m["p"] >= 0.5 else b                 # no Monte Carlo data: favorite
                self.picks[m["key"]] = w
                n += 1
        self.walk()
        return n, stage, used

    def fill_actual(self) -> int:
        """Pick the real winners (past events) as long as our pairings match reality."""
        if not self.actual:
            return 0
        used, filled = set(), 0
        for _ in range(200):
            matches, done, _, _ = self.walk()
            pending = [m for m in matches if m["winner"] is None]
            if done or not pending:
                break
            progress = False
            for m in pending:
                pair = {m["a"], m["b"]}
                for i, r in enumerate(self.actual.matches):
                    if i not in used and {r.team1, r.team2} == pair:
                        used.add(i)
                        self.picks[m["key"]] = r.winner
                        filled += 1
                        progress = True
                        break
            if not progress or any(m["key"] not in self.picks for m in pending):
                break
        self.walk()
        return filled

    def undo_round(self):
        matches, *_ = self.walk()
        decided = [m for m in matches if m["key"] in self.picks]
        if decided:
            last = (decided[-1]["stage"], decided[-1]["round"])
            for m in decided:
                if (m["stage"], m["round"]) == last:
                    self.picks.pop(m["key"], None)

    # ---------------------------------------------------------------- MC
    def mc_args(self, n_sims: int, lock_picks: bool = True) -> dict:
        """Snapshot of everything the Monte Carlo needs (so it can run in a worker thread)."""
        names, idx, R, bonus = self._arrays()
        return dict(event=self.build_event(idx), team_names=names, ratings=R,
                    scale=self.weights.scale, noise_sd=self.weights.noise_sd,
                    bo_temp=self.weights.bo_temp(), pair_rules=self.pair_rules(idx),
                    forced=self.forced_ids(idx) if lock_picks else None,
                    stage_temp=self.stage_temp(), stage_bonus=bonus, team_temp=self.team_temps(names),
                    n_sims=n_sims)

    def run_mc(self, n_sims: int, lock_picks: bool = True, progress=None) -> MCResult:
        res = run_monte_carlo(**self.mc_args(n_sims, lock_picks), progress=progress)
        self.last_result = res
        return res

    def win_prob(self, a: str, b: str, bo: int, stage: str | None = None) -> float:
        names, idx, R, bonus = self._arrays()
        ctx = Ctx(R.tolist(), random.Random(0), self.weights.scale, self.weights.bo_temp(),
                  self.pair_rules(idx), {}, self.stage_temp(), bonus, self.team_temps(names))
        return ctx.prob(idx[a], idx[b], bo, stage)
