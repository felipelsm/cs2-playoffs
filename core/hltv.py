"""
OPTIONAL HLTV scraper for upcoming events and their team lists.

Heads-up:
  * HLTV sits behind Cloudflare. Plain `requests` gets blocked, so this uses
    `curl_cffi`, which impersonates a real Chrome TLS fingerprint. It works
    most of the time but can break whenever HLTV/Cloudflare changes things.
  * HLTV's terms don't welcome automated scraping. Keep it light: everything
    is cached for 6 hours and requests are spaced out. Personal use only.
  * If it fails, the app still works fully: pick teams by hand or use a preset.
"""
from __future__ import annotations

import datetime as dt
import difflib
import json
import re
import time
from dataclasses import dataclass, asdict
from pathlib import Path

from bs4 import BeautifulSoup

BASE = "https://www.hltv.org"
CACHE_DIR = Path.home() / ".cache" / "cs2sim" / "hltv"
TTL = 6 * 3600
MIN_GAP = 1.5
_last_request = 0.0


@dataclass
class Event:
    id: int
    name: str
    url: str
    start: str = ""        # YYYY-MM-DD if known
    location: str = ""
    prize: str = ""
    teams_count: str = ""
    featured: bool = False


class HLTVError(RuntimeError):
    pass


def _fetch(path: str) -> str:
    global _last_request
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    key = re.sub(r"[^a-zA-Z0-9]+", "_", path).strip("_") or "root"
    cache = CACHE_DIR / f"{key}.html"
    if cache.exists() and time.time() - cache.stat().st_mtime < TTL:
        return cache.read_text()

    try:
        from curl_cffi import requests as creq
    except ImportError as e:
        raise HLTVError("curl_cffi is not installed (pip install curl_cffi)") from e

    wait = MIN_GAP - (time.time() - _last_request)
    if wait > 0:
        time.sleep(wait)
    try:
        r = creq.get(BASE + path, impersonate="chrome", timeout=25)
    except Exception as e:  # network errors
        raise HLTVError(f"Request failed: {e}") from e
    _last_request = time.time()
    if r.status_code != 200 or "challenge-platform" in r.text[:5000]:
        raise HLTVError(f"HLTV blocked the request (HTTP {r.status_code}). Try again later.")
    cache.write_text(r.text)
    return r.text


def _unix_to_date(v: str) -> str:
    try:
        return dt.datetime.utcfromtimestamp(int(v) / 1000).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return ""


def upcoming_events(limit: int = 40) -> list[Event]:
    html = _fetch("/events")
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
        name_el = a.select_one(".big-event-name, .event-name-small .text-ellipsis, .text-ellipsis")
        name = name_el.get_text(strip=True) if name_el else a.get_text(" ", strip=True)[:80]
        date_el = a.select_one("[data-unix]")
        loc_el = a.select_one(".big-event-location, .smallCountry .col-desc, .location-top-teams")
        vals = [td.get_text(" ", strip=True) for td in a.select(".col-value")]
        prize = next((v for v in vals if "$" in v), "")
        teams = next((v for v in vals if re.fullmatch(r"\d+\+?", v)), "")
        events[eid] = Event(
            id=eid,
            name=name,
            url=BASE + a["href"],
            start=_unix_to_date(date_el["data-unix"]) if date_el else "",
            location=loc_el.get_text(" ", strip=True) if loc_el else "",
            prize=prize,
            teams_count=teams,
            featured="big-event" in classes,
        )

    if not events:
        raise HLTVError("Fetched the events page but couldn't parse it (layout may have changed).")
    today = dt.date.today().isoformat()
    out = [e for e in events.values() if not e.start or e.start >= today]
    out.sort(key=lambda e: (not e.featured, e.start or "9999"))
    return out[:limit]


def event_teams(event: Event) -> list[tuple[str, int | None]]:
    """[(team name, hltv team id or None)] for an event's attending teams."""
    path = event.url.replace(BASE, "")
    html = _fetch(path)
    soup = BeautifulSoup(html, "html.parser")
    out: list[tuple[str, int | None]] = []
    seen = set()
    box = soup.select_one(".teams-attending") or soup
    for a in box.select("a[href^='/team/']"):
        m = re.match(r"/team/(\d+)/", a.get("href", ""))
        name_el = a.select_one(".text, .team-name") or a
        name = name_el.get_text(" ", strip=True)
        if not name or name.lower() == "tbd" or name in seen:
            continue
        seen.add(name)
        out.append((name, int(m.group(1)) if m else None))
    if not out:
        for el in soup.select(".teams-attending .team-name .text, .team-box .team-name"):
            t = el.get_text(" ", strip=True)
            if t and t not in seen and t.lower() != "tbd":
                seen.add(t)
                out.append((t, None))
    return out


def find_team_id(name: str) -> int | None:
    """HLTV's search endpoint returns JSON with matching teams."""
    ids = _load_ids()
    if name in ids:
        return ids[name]
    txt = _fetch(f"/search?term={requests_quote(name)}")   # HLTVError propagates (blocked)
    try:
        data = json.loads(txt)
    except ValueError:
        return None
    tid = _pick_id(data, name)
    if tid:
        ids[name] = tid
        _save_ids(ids)
    return tid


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


def _pick_id(data, name: str) -> int | None:
    for block in data if isinstance(data, list) else [data]:
        for t in block.get("teams", []) if isinstance(block, dict) else []:
            if _norm(t.get("name", "")) == _norm(name):
                return int(t["id"])
    for block in data if isinstance(data, list) else [data]:
        teams = block.get("teams", []) if isinstance(block, dict) else []
        if teams:
            return int(teams[0]["id"])
    return None


def requests_quote(s: str) -> str:
    from urllib.parse import quote
    return quote(s)


@dataclass
class Result:
    date: str
    opponent: str
    win: bool


def team_results(team_id: int, team_name: str, since: str) -> list[Result]:
    """Results of one team since a date (YYYY-MM-DD), newest first page only."""
    html = _fetch(f"/results?team={team_id}")
    soup = BeautifulSoup(html, "html.parser")
    out: list[Result] = []
    for con in soup.select(".result-con"):
        unix = con.get("data-zonedgrouping-entry-unix")
        date = _unix_to_date(unix) if unix else ""
        if not date or date <= since:
            continue
        t1 = con.select_one(".team1 .team")
        t2 = con.select_one(".team2 .team")
        if not t1 or not t2:
            continue
        n1, n2 = t1.get_text(strip=True), t2.get_text(strip=True)
        me_first = _norm(n1) == _norm(team_name) or (_norm(n2) != _norm(team_name) and
                                                      difflib.SequenceMatcher(None, _norm(n1), _norm(team_name)).ratio() >
                                                      difflib.SequenceMatcher(None, _norm(n2), _norm(team_name)).ratio())
        mine, theirs = (t1, t2) if me_first else (t2, t1)
        won = "team-won" in (mine.get("class") or [])
        lost_other = "team-won" in (theirs.get("class") or [])
        if not won and not lost_other:
            continue
        out.append(Result(date=date, opponent=theirs.get_text(strip=True), win=won))
    return out


# ---------------------------------------------------------------------------
# Name matching HLTV -> VRS
# ---------------------------------------------------------------------------
ALIASES = {
    "team vitality": "Vitality", "team spirit": "Spirit", "navi": "Natus Vincere",
    "nip": "Ninjas in Pyjamas", "team liquid": "Liquid", "faze clan": "FaZe",
    "betboom team": "BETBOOM", "team falcons": "Falcons", "heroic": "HEROIC",
}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def match_to_vrs(hltv_names: list[str], vrs_names: list[str]) -> dict[str, str | None]:
    by_norm = {_norm(n): n for n in vrs_names}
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
