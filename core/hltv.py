"""
HLTV scraping: upcoming events, past events (archive), event details
(teams, placements, dates), event results, and team results.

Fetching is pluggable. HLTV sits behind Cloudflare, which blocks plain HTTP
clients, so the GUI installs a fetcher backed by a real (hidden) Chromium via
Qt WebEngine. Without it, curl_cffi is tried.

All pages are cached in ~/.cache/cs2sim/hltv. Pages of finished events are
cached for 30 days (they don't change); everything else for 6 hours.

Keep usage light and personal: HLTV's terms don't welcome scraping.
"""
from __future__ import annotations

import datetime as dt
import difflib
import json
import re
import threading
import time
from dataclasses import dataclass, asdict, field
from pathlib import Path
from urllib.parse import quote

from bs4 import BeautifulSoup

BASE = "https://www.hltv.org"
CACHE_DIR = Path.home() / ".cache" / "cs2sim" / "hltv"
SHORT_TTL = 6 * 3600
LONG_TTL = 30 * 24 * 3600
MIN_GAP = 1.5

_lock = threading.Lock()
_last_request = 0.0
_fetcher = None          # callable(url:str, as_text:bool) -> str, may raise HLTVError


class HLTVError(RuntimeError):
    pass


def set_fetcher(fn):
    """Install a custom fetcher (the GUI uses a Qt WebEngine browser)."""
    global _fetcher
    _fetcher = fn


def _curl_fetch(url: str, as_text: bool = False) -> str:
    try:
        from curl_cffi import requests as creq
    except ImportError as e:
        raise HLTVError("curl_cffi is not installed") from e
    last = None
    for imp in ("chrome", "safari", "firefox"):
        try:
            r = creq.get(url, impersonate=imp, timeout=25)
        except Exception as e:  # noqa: BLE001
            last = f"request failed ({e})"
            continue
        if r.status_code == 200 and "challenge-platform" not in r.text[:5000]:
            return r.text
        last = f"HTTP {r.status_code}"
    raise HLTVError(f"HLTV blocked the request ({last}).")


def _fetch(path: str, ttl: int = SHORT_TTL, as_text: bool = False) -> str:
    global _last_request
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    key = re.sub(r"[^a-zA-Z0-9]+", "_", path).strip("_")[:180] or "root"
    cache = CACHE_DIR / f"{key}.html"
    if cache.exists() and time.time() - cache.stat().st_mtime < ttl:
        return cache.read_text()
    with _lock:
        wait = MIN_GAP - (time.time() - _last_request)
        if wait > 0:
            time.sleep(wait)
        try:
            txt = (_fetcher or _curl_fetch)(BASE + path, as_text)
        finally:
            _last_request = time.time()
    cache.write_text(txt)
    return txt


def _unix_to_date(v) -> str:
    try:
        return dt.datetime.utcfromtimestamp(int(v) / 1000).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return ""


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


# =============================================================================
# Events (upcoming + archive)
# =============================================================================
@dataclass
class Event:
    id: int
    name: str
    url: str
    start: str = ""
    end: str = ""
    location: str = ""
    prize: str = ""
    teams_count: str = ""
    featured: bool = False
    past: bool = False
    etype: str = ""         # HLTV's event type text: "Online", "Intl. LAN", "Major", "Reg. LAN", "Local LAN"...


def parse_event_list(html: str, past: bool = False) -> list[Event]:
    soup = BeautifulSoup(html, "html.parser")
    events: dict[int, Event] = {}
    for a in soup.select('a[href^="/events/"]'):
        m = re.match(r"/events/(\d+)/", a.get("href", ""))
        if not m:
            continue
        classes = " ".join(a.get("class", []))
        if not any(c in classes for c in ("big-event", "small-event", "ongoing-event")):
            continue
        eid = int(m.group(1))
        if eid in events:
            continue
        name_el = a.select_one(".big-event-name, .event-name-small .text-ellipsis, .text-ellipsis, .event-name")
        name = name_el.get_text(strip=True) if name_el else a.get_text(" ", strip=True)[:80]
        dates = [_unix_to_date(s.get("data-unix")) for s in a.select("[data-unix]")]
        dates = [d for d in dates if d]
        loc_el = a.select_one(".big-event-location, .smallCountry .col-desc, .location-top-teams")
        vals = [td.get_text(" ", strip=True) for td in a.select(".col-value")]
        prize = next((v for v in vals if "$" in v), "")
        teams = next((v for v in vals if re.fullmatch(r"\d+\+?", v)), "")
        etype = next((v for v in vals + [td.get_text(" ", strip=True) for td in a.select("td")]
                      if _etype_key(v)), "")
        events[eid] = Event(
            id=eid, name=name, url=BASE + a["href"],
            start=dates[0] if dates else "", end=dates[-1] if dates else "",
            location=loc_el.get_text(" ", strip=True) if loc_el else "",
            prize=prize, teams_count=teams, featured="big-event" in classes, past=past, etype=etype,
        )
    return list(events.values())


# ---- event type & prize, checked on our side (HLTV doesn't always apply its URL filters) ----
_TYPE_WORDS = {"major": "MAJOR", "intl. lan": "INTLLAN", "international lan": "INTLLAN", "reg. lan": "REGIONALLAN",
               "regional lan": "REGIONALLAN", "local lan": "LOCALLAN", "online": "ONLINE", "lan": "INTLLAN"}


def _etype_key(text: str) -> str:
    t = (text or "").strip().lower()
    return _TYPE_WORDS.get(t, "")


def prize_value(e: "Event") -> int | None:
    m = re.search(r"\$\s*([\d,\.]+)\s*([kKmM]?)", e.prize or "")
    if not m:
        return None
    try:
        v = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    mult = {"k": 1e3, "m": 1e6}.get(m.group(2).lower(), 1)
    return int(v * mult)


def event_matches_filter(e: "Event", kind: str, prize_min: int) -> bool:
    allowed = ARCHIVE_TYPES.get(kind, [])
    if allowed:
        key = _etype_key(e.etype)
        if key:
            if key not in allowed:
                return False
        else:
            # type unknown: never let obvious online events through a LAN filter
            text = f"{e.location} {e.name}".lower()
            if "online" in text:
                return False
    if prize_min:
        v = prize_value(e)
        if v is None or v < prize_min:
            return False
    return True


def upcoming_events(limit: int = 60) -> list[Event]:
    evs = parse_event_list(_fetch("/events"))
    if not evs:
        raise HLTVError("Fetched HLTV's events page but couldn't read it (layout may have changed).")
    today = dt.date.today().isoformat()
    out = [e for e in evs if not e.end or e.end >= today]
    out.sort(key=lambda e: (not e.featured, e.start or "9999"))
    return out[:limit]


ARCHIVE_TYPES = {
    "Majors": ["MAJOR"],
    "International LANs": ["MAJOR", "INTLLAN"],
    "All LANs": ["MAJOR", "INTLLAN", "REGIONALLAN", "LOCALLAN"],
    "Everything": [],
}


def archive_events(start: str, end: str, kind: str = "International LANs", prize_min: int = 0,
                   pages: int | None = None, want: int | None = None, progress=None) -> list[Event]:
    """
    Past events between two dates (YYYY-MM-DD), newest first.
    Keeps reading HLTV's archive (50 events per page) until it runs out,
    `pages` pages have been read, or `want` events have been found.
    """
    out: list[Event] = []
    seen = set()
    max_pages = pages or 60            # safety cap: 3,000 events
    for page in range(max_pages):
        q = f"/events/archive?startDate={start}&endDate={end}"
        for t in ARCHIVE_TYPES.get(kind, []):
            q += f"&eventType={t}"
        if prize_min:
            q += f"&prizeMin={prize_min}"
        if page:
            q += f"&offset={page * 50}"
        evs = parse_event_list(_fetch(q, ttl=SHORT_TTL), past=True)
        new = [e for e in evs if e.id not in seen]
        if not new:
            break
        for e in new:
            seen.add(e.id)
        out += [e for e in new if event_matches_filter(e, kind, prize_min)]
        if progress:
            progress(f"Loaded {len(out)} events from HLTV's archive…")
        if len(evs) < 50 or (want and len(out) >= want):
            break
    today = dt.date.today().isoformat()
    out = [e for e in out if not e.end or e.end < today]
    out.sort(key=lambda e: e.end or e.start, reverse=True)
    return out


# =============================================================================
# Event details
# =============================================================================
_PLACE_RE = re.compile(r"\b(\d+)(?:st|nd|rd|th)?\s*(?:-\s*(\d+))?(?:st|nd|rd|th)\b")


def norm_place(text: str) -> str | None:
    """'1st' -> '1', '3-4th' -> '3-4', '9-11th' -> '9-11'."""
    m = _PLACE_RE.search(text.replace("–", "-"))
    if not m:
        return None
    lo, hi = m.group(1), m.group(2)
    return f"{lo}-{hi}" if hi and hi != lo else lo


@dataclass
class EventDetails:
    id: int
    name: str
    start: str = ""
    end: str = ""
    teams: list = field(default_factory=list)        # [(name, hltv id or None)]
    placements: dict = field(default_factory=dict)   # team name -> '3-4'
    prize: str = ""


def parse_event_page(html: str, event: Event) -> EventDetails:
    soup = BeautifulSoup(html, "html.parser")
    det = EventDetails(id=event.id, name=event.name, start=event.start, end=event.end, prize=event.prize)
    h = soup.select_one(".event-hub-title, h1")
    if h and h.get_text(strip=True):
        det.name = h.get_text(strip=True)
    dates = [_unix_to_date(s.get("data-unix")) for s in soup.select(".eventdate [data-unix], td.eventdate [data-unix]")]
    dates = [d for d in dates if d]
    if dates:
        det.start, det.end = dates[0], dates[-1]

    # teams attending
    seen = set()
    box = soup.select_one(".teams-attending")
    if box:
        for a in box.select("a[href^='/team/']"):
            m = re.match(r"/team/(\d+)/", a.get("href", ""))
            name_el = a.select_one(".text, .team-name") or a
            name = name_el.get_text(" ", strip=True) or (a.select_one("img") or {}).get("title", "")
            if name and name.lower() != "tbd" and name not in seen:
                seen.add(name)
                det.teams.append((name, int(m.group(1)) if m else None))

    # placements (prize distribution)
    for pl in soup.select(".placements .placement, .placement"):
        a = pl.select_one("a[href^='/team/']")
        if not a:
            continue
        name_el = a.select_one(".text, .team-name") or a
        name = name_el.get_text(" ", strip=True)
        if not name:
            img = a.select_one("img")
            name = img.get("title", "") if img else ""
        place = None
        for d in pl.find_all("div", recursive=False):
            place = norm_place(d.get_text(" ", strip=True))
            if place:
                break
        place = place or norm_place(pl.get_text(" ", strip=True))
        if name and place and name not in det.placements:
            det.placements[name] = place
            if name not in seen:
                m = re.match(r"/team/(\d+)/", a.get("href", ""))
                seen.add(name)
                det.teams.append((name, int(m.group(1)) if m else None))
    return det


def event_details(event: Event) -> EventDetails:
    path = event.url.replace(BASE, "")
    ttl = LONG_TTL if event.past else SHORT_TTL
    return parse_event_page(_fetch(path, ttl=ttl), event)


def event_teams(event: Event) -> list[tuple[str, int | None]]:
    return event_details(event).teams


# =============================================================================
# Results
# =============================================================================
@dataclass
class ResultMatch:
    date: str
    team1: str
    team2: str
    winner: str
    score1: int
    score2: int
    bo: int
    match_id: int = 0
    unix: int = 0


def _bo_from_score(a: int, b: int) -> int:
    hi = max(a, b)
    if hi >= 4:      # round score => single map
        return 1
    if hi == 3:
        return 5
    if hi == 2:
        return 3
    return 1


def parse_results(html: str) -> list[ResultMatch]:
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for con in soup.select(".result-con"):
        link = con.select_one("a[href^='/matches/']")
        mid = 0
        if link and (m := re.match(r"/matches/(\d+)/", link.get("href", ""))):
            mid = int(m.group(1))
        if mid and mid in seen:
            continue
        unix = con.get("data-zonedgrouping-entry-unix") or (con.select_one("[data-unix]") or {}).get("data-unix")
        date = _unix_to_date(unix) if unix else ""
        t1 = con.select_one(".team1 .team")
        t2 = con.select_one(".team2 .team")
        sc = con.select_one(".result-score")
        if not (t1 and t2 and sc):
            continue
        nums = [int(x) for x in re.findall(r"\d+", sc.get_text(" ", strip=True))]
        if len(nums) < 2:
            continue
        s1, s2 = nums[0], nums[1]
        n1, n2 = t1.get_text(strip=True), t2.get_text(strip=True)
        if "team-won" in (t1.get("class") or []):
            win = n1
        elif "team-won" in (t2.get("class") or []):
            win = n2
        elif s1 != s2:
            win = n1 if s1 > s2 else n2
        else:
            continue
        seen.add(mid)
        out.append(ResultMatch(date=date, team1=n1, team2=n2, winner=win, score1=s1, score2=s2,
                               bo=_bo_from_score(s1, s2), match_id=mid, unix=int(unix or 0)))
    return out


def event_results(event: Event) -> list[ResultMatch]:
    ttl = LONG_TTL if event.past else SHORT_TTL
    out: list[ResultMatch] = []
    seen = set()
    for offset in (0, 100, 200):
        q = f"/results?event={event.id}" + (f"&offset={offset}" if offset else "")
        page = parse_results(_fetch(q, ttl=ttl))
        new = [r for r in page if (r.match_id or id(r)) not in seen]
        for r in new:
            seen.add(r.match_id or id(r))
        out += new
        if len(page) < 100:
            break
    out.sort(key=lambda r: (r.unix, r.date))
    return out


# =============================================================================
# Teams
# =============================================================================
def _ids_file() -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return CACHE_DIR / "team_ids.json"


def _load_ids() -> dict:
    try:
        return json.loads(_ids_file().read_text())
    except (OSError, ValueError):
        return {}


def _save_ids(ids: dict):
    _ids_file().write_text(json.dumps(ids))


def find_team_id(name: str) -> int | None:
    ids = _load_ids()
    if name in ids:
        return ids[name]
    txt = _fetch(f"/search?term={quote(name)}", as_text=True)
    try:
        data = json.loads(txt)
    except ValueError:
        return None
    blocks = data if isinstance(data, list) else [data]
    teams = [t for b in blocks if isinstance(b, dict) for t in b.get("teams", [])]
    pick = next((t for t in teams if _norm(t.get("name", "")) == _norm(name)), teams[0] if teams else None)
    if not pick:
        return None
    ids[name] = int(pick["id"])
    _save_ids(ids)
    return ids[name]


@dataclass
class Result:
    date: str
    opponent: str
    win: bool


def team_results(team_id: int, team_name: str, since: str) -> list[Result]:
    out = []
    for r in parse_results(_fetch(f"/results?team={team_id}")):
        if not r.date or r.date <= since:
            continue
        me_first = _norm(r.team1) == _norm(team_name) or (
            _norm(r.team2) != _norm(team_name)
            and difflib.SequenceMatcher(None, _norm(r.team1), _norm(team_name)).ratio()
            > difflib.SequenceMatcher(None, _norm(r.team2), _norm(team_name)).ratio())
        mine, theirs = (r.team1, r.team2) if me_first else (r.team2, r.team1)
        out.append(Result(date=r.date, opponent=theirs, win=r.winner == mine))
    return out


# =============================================================================
# HLTV name -> VRS name
# =============================================================================
ALIASES = {
    "team vitality": "Vitality", "team spirit": "Spirit", "navi": "Natus Vincere",
    "nip": "Ninjas in Pyjamas", "team liquid": "Liquid", "faze clan": "FaZe",
    "betboom team": "BETBOOM", "team falcons": "Falcons", "heroic": "HEROIC",
}


def match_to_vrs(hltv_names: list[str], vrs_names: list[str]) -> dict[str, str | None]:
    by_norm = {}
    for n in vrs_names:
        by_norm.setdefault(_norm(n), n)
    out = {}
    for h in hltv_names:
        if h.lower() in ALIASES and ALIASES[h.lower()] in vrs_names:
            out[h] = ALIASES[h.lower()]
            continue
        n = _norm(h)
        if n in by_norm:
            out[h] = by_norm[n]
            continue
        stripped = _norm(re.sub(r"^team\s+", "", h, flags=re.I))
        if stripped in by_norm:
            out[h] = by_norm[stripped]
            continue
        close = difflib.get_close_matches(n, list(by_norm), n=1, cutoff=0.8)
        out[h] = by_norm[close[0]] if close else None
    return out


def events_to_json(events: list[Event]) -> str:
    return json.dumps([asdict(e) for e in events])
