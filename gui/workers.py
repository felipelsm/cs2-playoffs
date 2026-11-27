"""
Run slow things (downloads, Monte Carlo) off the UI thread.

Crash-safety notes:
  * Python keeps a strong reference to every running task, and only drops it a
    moment after the task has reported back, so Qt never touches a deleted object.
  * Callbacks run on the UI thread and are wrapped: an error in a callback is
    reported, it never takes the app down.
"""
from __future__ import annotations

import traceback

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Signal

_alive: set = set()


class WorkerSignals(QObject):
    finished = Signal(object)
    error = Signal(str)
    progress = Signal(object)


class Worker(QRunnable):
    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self.fn, self.args, self.kwargs = fn, args, kwargs
        self.signals = WorkerSignals()
        self.setAutoDelete(False)          # Python owns it (see _alive)

    def run(self):
        try:
            res = self.fn(*self.args, progress=self.signals.progress.emit, **self.kwargs)
        except Exception as e:  # noqa: BLE001
            if e.__class__.__name__ != "MCCancelled":
                traceback.print_exc()
                from core.applog import log
                log("Background task failed:\n" + traceback.format_exc())
            self.signals.error.emit(str(e) or e.__class__.__name__)
            return
        self.signals.finished.emit(res)


def _safe(cb, on_error=None):
    def wrapped(*a):
        try:
            cb(*a)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            from core.applog import log
            log("UI callback failed:\n" + traceback.format_exc())
            if on_error is not None and cb is not on_error:
                try:
                    on_error(f"{e.__class__.__name__}: {e}")
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
    return wrapped


def _release(w):
    # give the thread pool time to finish with the runnable before Python lets go of it
    QTimer.singleShot(2000, lambda: _alive.discard(w))


def start(fn, *args, on_done=None, on_error=None, on_progress=None, **kwargs) -> Worker:
    w = Worker(fn, *args, **kwargs)
    _alive.add(w)
    w.signals.finished.connect(lambda *_: _release(w))
    w.signals.error.connect(lambda *_: _release(w))
    if on_done:
        w.signals.finished.connect(_safe(on_done, on_error))
    if on_error:
        w.signals.error.connect(_safe(on_error))
    if on_progress:
        w.signals.progress.connect(_safe(on_progress))
    QThreadPool.globalInstance().start(w)
    return w
