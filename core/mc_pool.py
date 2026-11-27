"""
Monte Carlo in separate processes.

Why: Python lets only one thread run Python code at a time (the GIL). A long
simulation in a background *thread* starves the window's thread, so the app
freezes ("not responding"). Separate *processes* each have their own Python,
so the window stays responsive, and the work is split across CPU cores, so
runs are faster too.

Workers are started once (in the background, right after the app opens) and
reused. Pause / stop use shared flags; progress is a shared array that the UI
polls with a timer. Nothing here touches Qt.
"""
from __future__ import annotations

import multiprocessing as mp
import os
import time
from concurrent.futures import ProcessPoolExecutor

from .tournaments import MCCancelled, finalize_counts, merge_counts, simulate_counts

MAX_SLOTS = 32

# ---- worker side (globals set once per worker process) ----------------------
_go = _cancel = _progress = None


def _init(go, cancel, progress):
    global _go, _cancel, _progress
    _go, _cancel, _progress = go, cancel, progress
    try:
        os.nice(5)                      # keep the desktop and the app window snappy
    except (AttributeError, OSError):
        pass


class _Ctl:
    def checkpoint(self):
        while not _go.wait(0.2):        # paused
            if _cancel.is_set():
                break
        if _cancel.is_set():
            raise MCCancelled("Simulation stopped")


def _chunk(args: dict, n: int, seed, slot: int) -> dict:
    def prog(x):
        _progress[slot] = x
    return simulate_counts(**args, n_sims=n, seed=seed, progress=prog, control=_Ctl())


def _chunk_plain(args: dict, n: int, seed) -> dict:
    return simulate_counts(**args, n_sims=n, seed=seed)


def _warm():
    return os.getpid()


# ---- UI side -----------------------------------------------------------------------
class MCPool:
    def __init__(self, workers: int | None = None):
        cpu = os.cpu_count() or 2
        self.n = max(1, min(workers or (cpu - 1), 8, MAX_SLOTS))
        self.ctx = mp.get_context("spawn")      # never fork a Qt process
        self.go = self.ctx.Event()
        self.go.set()
        self.cancel_ev = self.ctx.Event()
        self.progress = self.ctx.Array("d", MAX_SLOTS, lock=False)
        self.pool = None
        self.run = None

    def _ensure(self):
        if self.pool is None:
            self.pool = ProcessPoolExecutor(max_workers=self.n, mp_context=self.ctx, initializer=_init,
                                            initargs=(self.go, self.cancel_ev, self.progress))
        return self.pool

    def warm_up(self):
        """Start the worker processes early so the first Run starts instantly."""
        try:
            pool = self._ensure()
            for _ in range(self.n):
                pool.submit(_warm)
        except Exception:  # noqa: BLE001
            self.pool = None

    # ---- a run -------------------------------------------------------------------
    def start(self, args: dict, n_sims: int, seed=None):
        """Split the run into chunks across the worker processes."""
        if self.run is not None:
            raise RuntimeError("A simulation is already running")
        self.cancel_ev.clear()
        self.go.set()
        k = max(1, min(self.n, n_sims // 500 or 1))
        sizes = [n_sims // k + (1 if i < n_sims % k else 0) for i in range(k)]
        for i in range(MAX_SLOTS):
            self.progress[i] = 0.0
        try:
            pool = self._ensure()
            futs = [pool.submit(_chunk, args, sz, None if seed is None else seed + i, i)
                    for i, sz in enumerate(sizes)]
        except Exception:  # noqa: BLE001  (broken pool -> rebuild once)
            self.shutdown()
            pool = self._ensure()
            futs = [pool.submit(_chunk, args, sz, None if seed is None else seed + i, i)
                    for i, sz in enumerate(sizes)]
        self.run = {"futs": futs, "sizes": sizes, "n": n_sims, "t0": time.time(), "paused_for": 0.0,
                    "paused_at": None, "event": args["event"], "names": args["team_names"]}

    def fraction(self) -> float:
        r = self.run
        if not r:
            return 0.0
        done = sum(self.progress[i] * sz for i, sz in enumerate(r["sizes"]))
        return min(1.0, done / max(1, r["n"]))

    def poll(self):
        """
        None while running; otherwise ("ok", MCResult) or ("stopped", None) or ("error", message).
        Merging the counts is quick, so it's done right here.
        """
        r = self.run
        if not r:
            return None
        if not all(f.done() for f in r["futs"]):
            return None
        self.run = None
        if self.cancel_ev.is_set():
            return ("stopped", None)
        try:
            parts = [f.result() for f in r["futs"]]
        except MCCancelled:
            return ("stopped", None)
        except Exception as e:  # noqa: BLE001
            self.shutdown()             # a crashed worker breaks the pool; start fresh next time
            return ("error", f"{e.__class__.__name__}: {e}")
        secs = time.time() - r["t0"] - r["paused_for"]
        res = finalize_counts(r["event"].stages(), r["names"], merge_counts(parts), r["n"], secs)
        return ("ok", res)

    def run_blocking(self, args: dict, n_sims: int, seed=None):
        """
        Run a whole simulation in the worker processes and wait for it (call this from
        a background thread, never the UI thread). Unaffected by pause/stop of the main run.
        """
        k = max(1, min(self.n, n_sims // 500 or 1))
        sizes = [n_sims // k + (1 if i < n_sims % k else 0) for i in range(k)]
        t0 = time.time()
        pool = self._ensure()
        futs = [pool.submit(_chunk_plain, args, sz, None if seed is None else seed + i)
                for i, sz in enumerate(sizes)]
        parts = [f.result() for f in futs]
        return finalize_counts(args["event"].stages(), args["team_names"], merge_counts(parts), n_sims,
                               time.time() - t0)

    def pause(self):
        if self.run and self.run["paused_at"] is None:
            self.go.clear()
            self.run["paused_at"] = time.time()

    def resume(self):
        if self.run and self.run["paused_at"] is not None:
            self.run["paused_for"] += time.time() - self.run["paused_at"]
            self.run["paused_at"] = None
        self.go.set()

    @property
    def paused(self) -> bool:
        return not self.go.is_set()

    def stop(self):
        """Stop the current run; workers notice within ~100 simulations."""
        if self.run:
            self.cancel_ev.set()
            self.go.set()
            for f in self.run["futs"]:
                f.cancel()

    def shutdown(self):
        if self.pool is not None:
            self.cancel_ev.set()
            self.go.set()
            try:
                self.pool.shutdown(wait=False, cancel_futures=True)
            except Exception:  # noqa: BLE001
                pass
            self.pool = None
