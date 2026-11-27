"""Small log file for troubleshooting: ~/.cache/cs2sim/app.log (kept under ~1 MB)."""
from __future__ import annotations

import datetime as dt
import threading
from pathlib import Path

PATH = Path.home() / ".cache" / "cs2sim" / "app.log"
_lock = threading.Lock()


def log(msg: str):
    try:
        PATH.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            if PATH.exists() and PATH.stat().st_size > 1_000_000:
                PATH.replace(PATH.with_suffix(".old.log"))
            with PATH.open("a") as f:
                f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}\n")
    except OSError:
        pass
