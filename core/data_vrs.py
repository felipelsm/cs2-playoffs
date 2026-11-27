"""
Data layer: Valve Regional Standings (VRS) from Valve's official GitHub repo.

Valve publishes monthly global standings plus a "details" page for every
roster listing its last ~6 months of matches (match id, date, opponent, W/L;
match data provided by HLTV) and the events where it won prize money.

From that we get, with no manual input:
  * VRS points and rank
  * last-3-months win rate, win rate vs the top 20
  * results vs VRS expectation
  * days since last match (cold) and matches in the last N days (fatigue)
  * late-event (playoff) results -> playoff dropoff
Older monthly snapshots are used to back-test and auto-calibrate the model.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, asdict
from pathlib import Path

import requests

REPO = "ValveSoftware/counter-strike_regional_standings"
RAW = f"https://raw.githubusercontent.com/{REPO}/main"
API = f"https://api.github.com/repos/{REPO}/contents"

CACHE_DIR = Path.home() / ".cache" / "cs2sim" / "vrs"
HEADERS = {"User-Agent": "cs2sim/2.0 (personal Monte Carlo tool)"}
_session = requests.Session()
_session.headers.update(HEADERS)


# --------------------------------------------------------------------------
@dataclass
class Match:
    date: str          # YYYY-MM-DD
    opponent: str
    win: bool
    match_id: int = 0
    source: str = "vrs"   # "vrs" or "hltv"


@dataclass
class Team:
    name: str
    rank: int
    points: float
    roster: str
    details_path: str
    region: str = ""
    matches: list[Match] = field(default_factory=list)
    event_dates: list[str] = field(default_factory=list)   # end dates of events it cashed at
    loaded: bool = False

    @property
    def label(self) -> str:
        return f"{self.name} (#{self.rank})"


def _cache(name: str) -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return CACHE_DIR / name


def _get_text(url: str, cache_name: str | None, force: bool = False) -> str:
    if cache_name:
        p = _cache(cache_name)
        if p.exists() and not force:
            return p.read_text()
    r = _session.get(url, timeout=25)
    r.raise_for_status()
    if cache_name:
        _cache(cache_name).write_text(r.text)
    return r.text


# --------------------------------------------------------------------------
# Snapshot discovery
# --------------------------------------------------------------------------
_STANDINGS_RE = re.compile(r"standings_global_(\d{4})_(\d{2})_(\d{2})\.md$")


def list_snapshot_dates(max_count: int = 6, today: dt.date | None = None) -> list[str]:
    """Newest-first list of standings dates 'YYYY_MM_DD'. Cached 12 h."""
    meta = _cache("snapshots.json")
    if meta.exists():
        m = json.loads(meta.read_text())
        if time.time() - m.get("checked", 0) < 12 * 3600 and len(m["dates"]) >= max_count:
            return m["dates"][:max_count]

    today = today or dt.date.today()
    dates: set[str] = set()
    for year in range(today.year, 2023, -1):
        try:
            r = _session.get(f"{API}/live/{year}", timeout=15)
            if r.status_code == 200:
                for f in r.json():
                    if isinstance(f, dict) and (mm := _STANDINGS_RE.search(f.get("name", ""))):
                        dates.add("_".join(mm.groups()))
        except requests.RequestException:
            pass
        if len(dates) >= max_count:
            break

    if not dates:
        # Fallback: Valve publishes early each month; probe days 1-12 of recent months.
        y, mo = today.year, today.month
        for _ in range(max_count + 3):
            found = False
            for day in range(1, 13):
                try:
                    d = dt.date(y, mo, day)
                except ValueError:
                    continue
                if d > today:
                    continue
                key = d.strftime("%Y_%m_%d")
                try:
                    if _session.head(f"{RAW}/live/{y}/standings_global_{key}.md", timeout=10).status_code == 200:
                        dates.add(key)
                        found = True
                        break
                except requests.RequestException:
                    pass
            mo -= 1
            if mo == 0:
                y, mo = y - 1, 12
            if len(dates) >= max_count:
                break
    out = sorted(dates, reverse=True)
    if not out:
        raise RuntimeError("Could not find any VRS standings on GitHub.")
    meta.write_text(json.dumps({"dates": out, "checked": time.time()}))
    return out[:max_count]


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------
_LINK_RE = re.compile(r"\((details/[^)]+\.md)\)")
_REGION_RE = re.compile(r"Region:\s*\[([^\]]+)\]")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def snapshot_for(date: dt.date) -> str:
    """Latest VRS snapshot published on or before `date` (no peeking at results)."""
    months_back = max(6, (dt.date.today().year - date.year) * 12 + dt.date.today().month - date.month + 3)
    dates = list_snapshot_dates(months_back)
    ok = [d for d in dates if dt.datetime.strptime(d, "%Y_%m_%d").date() <= date]
    if not ok:
        raise RuntimeError(f"No VRS snapshot exists before {date} (Valve's data starts in 2024).")
    return max(ok)


def seeding_snapshot_for(start: dt.date, min_days: int = 14) -> str:
    """
    Snapshot Valve uses for pre-event seeding: the latest one published at least
    ~2 weeks before the event (checked: Cologne Major 2026 (Jun 2) -> May 4,
    Singapore Major 2026 (Nov 25) -> Nov 2).
    """
    return snapshot_for(start - dt.timedelta(days=min_days))


def load_invitation(date_key: str) -> "VRSData":
    """Valve's global standings from the invitation folder (used for seeding). Falls back to live."""
    try:
        md = _get_text(f"{RAW}/invitation/{date_key[:4]}/standings_global_{date_key}.md",
                       f"invitation_global_{date_key}.md")
        teams = parse_standings(md)
        if teams:
            return VRSData(date_key, teams)
    except Exception:  # noqa: BLE001
        pass
    return VRSData.load(date_key)


def parse_standings(md: str) -> list[Team]:
    teams = []
    for line in md.splitlines():
        if not line.startswith("|"):
            continue
        c = _cells(line)
        if len(c) < 5 or not c[0].isdigit():
            continue
        link = _LINK_RE.search(c[4])
        teams.append(Team(name=c[2], rank=int(c[0]), points=float(c[1]), roster=c[3],
                          details_path=link.group(1) if link else ""))
    return teams


def parse_details(md: str) -> tuple[str, list[Match], list[str]]:
    region = m.group(1).strip() if (m := _REGION_RE.search(md)) else ""
    matches, events = [], []
    table = None
    for line in md.splitlines():
        if line.startswith("| Match Played"):
            table = "matches"; continue
        if line.startswith("| Event Date"):
            table = "events"; continue
        if not line.startswith("|"):
            if table and line.strip() == "" and (matches or events):
                table = None
            continue
        c = _cells(line)
        if table == "matches" and len(c) >= 5 and _DATE_RE.fullmatch(c[2]):
            mid = int(c[1]) if c[1].isdigit() else 0
            matches.append(Match(date=c[2], opponent=c[3], win=c[4].upper() == "W", match_id=mid))
        elif table == "events" and c and _DATE_RE.fullmatch(c[0]):
            events.append(c[0])
    return region, matches, events


# --------------------------------------------------------------------------
class VRSData:
    """One standings snapshot + lazily loaded per-team histories."""

    def __init__(self, date_key: str, teams: list[Team]):
        self.date_key = date_key
        self.date = dt.datetime.strptime(date_key, "%Y_%m_%d").date()
        self.teams = teams
        self.by_name: dict[str, Team] = {}
        for t in sorted(teams, key=lambda t: t.rank):
            self.by_name.setdefault(t.name, t)
        self.min_points = min((t.points for t in teams), default=400.0)
        self._top_cache: dict[int, set] = {}

    @classmethod
    def load(cls, date_key: str | None = None, force: bool = False) -> "VRSData":
        if date_key is None:
            date_key = list_snapshot_dates(1)[0]
        md = _get_text(f"{RAW}/live/{date_key[:4]}/standings_global_{date_key}.md",
                       f"standings_global_{date_key}.md", force)
        return cls(date_key, parse_standings(md))

    def load_history(self, team: Team) -> Team:
        if team.loaded or not team.details_path:
            return team
        fname = f"{self.date_key}__" + team.details_path.split("/")[-1]
        md = _get_text(f"{RAW}/live/{self.date_key[:4]}/{team.details_path}", fname)
        team.region, vrs_matches, team.event_dates = parse_details(md)
        team.matches = vrs_matches + [m for m in team.matches if m.source != "vrs"]
        team.loaded = True
        return team

    def load_histories(self, teams: list[Team], workers: int = 8, progress=None):
        todo = [t for t in teams if not t.loaded]
        done = 0
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for _ in ex.map(self.load_history, todo):
                done += 1
                if progress:
                    progress(done, len(todo))

    def get(self, name: str) -> Team | None:
        return self.by_name.get(name)

    def points_of(self, name: str) -> float:
        t = self.by_name.get(name)
        return t.points if t else self.min_points

    def top_n_names(self, n: int = 20) -> set[str]:
        if n not in self._top_cache:
            self._top_cache[n] = {t.name for t in self.ranked_teams(n)}
        return self._top_cache[n]

    def ranked_teams(self, limit: int | None = None) -> list[Team]:
        ts = sorted(self.by_name.values(), key=lambda t: t.rank)
        return ts[:limit] if limit else ts


# --------------------------------------------------------------------------
# Features
# --------------------------------------------------------------------------
def vrs_expected(r_team: float, r_opp: float) -> float:
    return 1.0 / (1.0 + 10 ** ((r_opp - r_team) / 400.0))


@dataclass
class TeamFeatures:
    name: str
    points: float
    rank: int
    n_recent: int = 0
    w_recent: int = 0
    n_top: int = 0
    w_top: int = 0
    overperf: float = 0.0           # mean(actual - expected), recent window
    days_since_last: int | None = None
    matches_window: int = 0
    # playoff dropoff inputs (late-event matches vs the rest, 6 months)
    n_late: int = 0
    late_resid: float = 0.0
    n_early: int = 0
    early_resid: float = 0.0
    hltv_extra: int = 0             # matches added from HLTV after the snapshot

    def as_dict(self):
        return asdict(self)


def compute_features(data: VRSData, team: Team, ref_date: dt.date, recent_days: int = 90,
                     top_n: int = 20, fatigue_window: int = 14, late_days: int = 3) -> TeamFeatures:
    data.load_history(team)
    top = data.top_n_names(top_n)
    f = TeamFeatures(name=team.name, points=team.points, rank=team.rank)
    start = ref_date - dt.timedelta(days=recent_days)
    fat_start = ref_date - dt.timedelta(days=fatigue_window)
    events = [dt.date.fromisoformat(e) for e in team.event_dates]

    diffs, late, early = [], [], []
    last = None
    seen = set()
    for m in team.matches:
        d = dt.date.fromisoformat(m.date)
        if d > ref_date:
            continue
        key = (m.date, m.opponent, m.win)
        if key in seen:
            continue
        seen.add(key)
        if m.source == "hltv":
            f.hltv_extra += 1
        last = d if last is None or d > last else last
        if d >= fat_start:
            f.matches_window += 1
        resid = (1.0 if m.win else 0.0) - vrs_expected(team.points, data.points_of(m.opponent))
        is_late = any(0 <= (e - d).days <= late_days for e in events)
        (late if is_late else early).append(resid)
        if d < start:
            continue
        f.n_recent += 1
        f.w_recent += int(m.win)
        if m.opponent in top and m.opponent != team.name:
            f.n_top += 1
            f.w_top += int(m.win)
        diffs.append(resid)

    f.overperf = sum(diffs) / len(diffs) if diffs else 0.0
    f.days_since_last = (ref_date - last).days if last else None
    f.n_late, f.late_resid = len(late), (sum(late) / len(late) if late else 0.0)
    f.n_early, f.early_resid = len(early), (sum(early) / len(early) if early else 0.0)
    return f
