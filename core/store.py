"""
Saved settings per tournament, in ~/.config/cs2sim/tournaments/<key>.json

What's saved for each tournament:
  * format & teams (seed order, Bo rules, options)
  * manual rating adjustments, per-team temperatures, matchup rules
  * model weights / chaos you changed (only the changes, so later
    auto-calibrations still reach everything you didn't touch)
  * your bracket picks
Also remembers the last tournament you had open, so the app reopens it.
"""
from __future__ import annotations

import dataclasses
import json
import re
import time
from pathlib import Path

from .model import Weights

DIR = Path.home() / ".config" / "cs2sim"
TOUR_DIR = DIR / "tournaments"
LAST = DIR / "last.json"
DEFAULTS = DIR / "default_weights.json"

_SKIP_WEIGHTS = {"calibrated", "calib_note"}


def _path(key: str) -> Path:
    TOUR_DIR.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", key)[:120]
    return TOUR_DIR / f"{safe}.json"


def _jsonable(x):
    if isinstance(x, (set, frozenset, tuple)):
        return [_jsonable(v) for v in x]
    if isinstance(x, list):
        return [_jsonable(v) for v in x]
    if isinstance(x, dict):
        return {str(k): _jsonable(v) for k, v in x.items()}
    return x


def snapshot(session) -> dict:
    """Everything worth saving about the current tournament."""
    from .session import TournamentConfig  # noqa: F401  (for type reference)

    cfg = dataclasses.asdict(session.cfg)
    auto = session.auto_weights.as_dict()
    cur = session.weights.as_dict()
    w_diff = {k: v for k, v in cur.items()
              if k not in _SKIP_WEIGHTS and auto.get(k) != v}
    picks = [[st, rnd, sorted(pair), w] for (st, rnd, pair), w in session.picks.items()]
    return _jsonable({
        "cfg": cfg,
        "manual": {k: v for k, v in session.manual.items() if v},
        "team_temp": {k: v for k, v in session.team_temp.items() if abs(v - 1.0) > 1e-9},
        "pair_rules": session.pair_rules_named,
        "weights": w_diff,
        "picks": picks,
        "saved": time.time(),
    })


def save(session, key: str, extra: dict | None = None):
    d = snapshot(session)
    if extra:
        d.update(_jsonable(extra))
    try:
        _path(key).write_text(json.dumps(d, indent=1))
    except OSError:
        pass


def load(key: str) -> dict | None:
    p = _path(key)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def delete(key: str):
    try:
        _path(key).unlink()
    except OSError:
        pass


def apply(session, d: dict, include_cfg: bool = True):
    """Restore saved settings into a session (call before recompute)."""
    from .session import TournamentConfig

    if include_cfg and d.get("cfg"):
        fields = {f.name for f in dataclasses.fields(TournamentConfig)}
        c = {k: v for k, v in d["cfg"].items() if k in fields}
        if "major_bo" in c:
            c["major_bo"] = tuple(c["major_bo"])
        known = set(session.team_names())
        for k in ("stage1", "stage2", "stage3", "teams"):
            if k in c:
                c[k] = [n for n in c[k] if n in known or (session.data and session.data.get(n))]
        session.cfg = TournamentConfig(**c)
    session.manual = {k: float(v) for k, v in d.get("manual", {}).items()}
    session.team_temp = {k: float(v) for k, v in d.get("team_temp", {}).items()}
    session.pair_rules_named = list(d.get("pair_rules", []))
    w = session.auto_weights.as_dict()
    w.update({k: v for k, v in d.get("weights", {}).items() if k not in _SKIP_WEIGHTS})
    session.weights = Weights.from_dict(w)
    session.picks = {(st, int(rnd), frozenset(pair)): win for st, rnd, pair, win in d.get("picks", [])}


def list_custom() -> list[str]:
    """Names of saved custom tournaments."""
    out = []
    if TOUR_DIR.exists():
        for p in sorted(TOUR_DIR.glob("custom_*.json")):
            try:
                out.append(json.loads(p.read_text())["cfg"]["name"])
            except (OSError, ValueError, KeyError):
                pass
    return out


def set_last(entry: dict):
    try:
        DIR.mkdir(parents=True, exist_ok=True)
        LAST.write_text(json.dumps(_jsonable(entry)))
    except OSError:
        pass


def get_last() -> dict | None:
    try:
        return json.loads(LAST.read_text())
    except (OSError, ValueError):
        return None


# ---- global defaults (e.g. from "Optimize with backtests") ---------------------------
def save_defaults(values: dict, note: str = ""):
    try:
        DIR.mkdir(parents=True, exist_ok=True)
        DEFAULTS.write_text(json.dumps({"weights": _jsonable(values), "note": note, "saved": time.time()}, indent=1))
    except OSError:
        pass


def load_defaults() -> dict | None:
    try:
        return json.loads(DEFAULTS.read_text())
    except (OSError, ValueError):
        return None


def clear_defaults():
    try:
        DEFAULTS.unlink()
    except OSError:
        pass


def with_defaults(w: Weights) -> Weights:
    """Calibrated weights with your saved defaults on top."""
    d = load_defaults()
    if not d:
        return w
    out = Weights.from_dict({**w.as_dict(), **{k: v for k, v in d.get("weights", {}).items()
                                               if k not in _SKIP_WEIGHTS}})
    out.calib_note = (w.calib_note + "  ·  " if w.calib_note else "") + (d.get("note") or "your saved defaults")
    return out


# ---- named pick sets (follow a tournament along and keep versions of your picks) ----
def _picks_path(key: str) -> Path:
    TOUR_DIR.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", key)[:120]
    return TOUR_DIR / f"picks_{safe}.json"


def picks_to_list(picks: dict) -> list:
    return [[st, int(rnd), sorted(pair), w] for (st, rnd, pair), w in picks.items()]


def picks_from_list(rows: list) -> dict:
    return {(st, int(rnd), frozenset(pair)): win for st, rnd, pair, win in rows}


def list_pick_sets(key: str) -> dict:
    """name -> {"picks": [...], "saved": ts}, newest first."""
    p = _picks_path(key)
    try:
        d = json.loads(p.read_text()) if p.exists() else {}
    except (OSError, ValueError):
        d = {}
    return dict(sorted(d.items(), key=lambda kv: -kv[1].get("saved", 0)))


def save_pick_set(key: str, name: str, picks: dict):
    d = list_pick_sets(key)
    d[name] = {"picks": picks_to_list(picks), "saved": time.time()}
    _picks_path(key).write_text(json.dumps(d, indent=1))


def delete_pick_set(key: str, name: str):
    d = list_pick_sets(key)
    if d.pop(name, None) is not None:
        _picks_path(key).write_text(json.dumps(d, indent=1))
