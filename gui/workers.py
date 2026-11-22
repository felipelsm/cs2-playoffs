"""Run slow things (downloads, Monte Carlo) off the UI thread."""
from __future__ import annotations

import traceback

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal


class WorkerSignals(QObject):
    finished = Signal(object)
    error = Signal(str)
    progress = Signal(object)


class Worker(QRunnable):
    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self.fn, self.args, self.kwargs = fn, args, kwargs
        self.signals = WorkerSignals()
        self.setAutoDelete(True)

    def run(self):
        try:
            res = self.fn(*self.args, progress=self.signals.progress.emit, **self.kwargs)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self.signals.error.emit(str(e) or e.__class__.__name__)
            return
        self.signals.finished.emit(res)


def start(fn, *args, on_done=None, on_error=None, on_progress=None, **kwargs) -> Worker:
    w = Worker(fn, *args, **kwargs)
    if on_done:
        w.signals.finished.connect(on_done)
    if on_error:
        w.signals.error.connect(on_error)
    if on_progress:
        w.signals.progress.connect(on_progress)
    QThreadPool.globalInstance().start(w)
    return w
