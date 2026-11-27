"""
Fetch HLTV pages through a real Chromium (Qt WebEngine).

HLTV is behind Cloudflare, which blocks normal HTTP clients (that's the 403).
A real browser engine passes the check like your normal browser would.
If Cloudflare wants a human click, a small window pops up so you can do it;
the cookie is kept in ~/.cache/cs2sim/web, so it's usually a one-time thing.

`fetch()` is called from worker threads and blocks until the page is ready;
the browser itself always runs on the UI thread.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QThread, QTimer, QUrl, Signal, Qt
from PySide6.QtWidgets import QDialog, QLabel, QVBoxLayout

from core.hltv import HLTVError
from core.applog import log

CHALLENGE_MARKERS = ("challenge-platform", "cf-chl", "cf_chl", "Just a moment", "Checking your browser",
                     "Verify you are human")


class WebFetcher(QObject):
    _request = Signal(str, bool, object)

    def __init__(self, parent_widget=None):
        super().__init__()
        from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEnginePage
        from PySide6.QtWebEngineWidgets import QWebEngineView

        store = Path.home() / ".cache" / "cs2sim" / "web"
        store.mkdir(parents=True, exist_ok=True)
        self.profile = QWebEngineProfile("cs2sim", self)
        self.profile.setPersistentStoragePath(str(store / "storage"))
        self.profile.setCachePath(str(store / "cache"))
        self.profile.setPersistentCookiesPolicy(QWebEngineProfile.ForcePersistentCookies)
        ua = self.profile.httpUserAgent()
        # drop the "QtWebEngine/x.y" token so we look like plain Chrome
        self.profile.setHttpUserAgent(" ".join(p for p in ua.split() if not p.startswith("QtWebEngine")))

        self.page = QWebEnginePage(self.profile, self)
        self.view = QWebEngineView()
        self.view.setPage(self.page)
        # Its own top-level window (no parent) that blocks the rest of the app while shown. This way it
        # always gets the clicks, even if another dialog (Optimize, Tournaments...) is open, and it
        # never re-stacks the main window.
        self.dialog = QDialog(None)
        self.dialog.setWindowModality(Qt.ApplicationModal)
        self.dialog.setWindowTitle("HLTV check: click the box")
        self.dialog.resize(900, 680)
        lay = QVBoxLayout(self.dialog)
        msg = QLabel("HLTV (Cloudflare) wants to make sure you're human. If you see a checkbox, click it. "
                     "This window closes by itself once the page loads.")
        msg.setWordWrap(True)
        lay.addWidget(msg)
        lay.addWidget(self.view, 1)

        self.page.loadStarted.connect(lambda: setattr(self, "_loading", True))
        self.page.loadFinished.connect(lambda ok: setattr(self, "_loading", False))
        self._request.connect(self._start, Qt.QueuedConnection)
        self.timer = QTimer(self)
        self.timer.setInterval(700)
        self.timer.timeout.connect(self._poll)
        self._cur = None
        self._loading = False

    # ---- called from worker threads -------------------------------------------
    def fetch(self, url: str, as_text: bool = False) -> str:
        if QThread.currentThread() is self.thread():
            raise HLTVError("internal: HLTV pages must be fetched from a background task")
        holder = {"event": threading.Event(), "html": None, "err": None}
        self._request.emit(url, as_text, holder)
        if not holder["event"].wait(200):
            raise HLTVError("HLTV took too long to load.")
        if holder["err"]:
            raise HLTVError(holder["err"])
        return holder["html"]

    # ---- UI thread --------------------------------------------------------------
    def _start(self, url, as_text, holder):
        self._cur = {"url": url, "as_text": as_text, "holder": holder, "t0": time.time(), "shown": False}
        self._loading = True
        self.page.load(QUrl(url))
        self.timer.start()

    def _poll(self):
        if not self._cur:
            self.timer.stop()
            return
        cur = self._cur
        if cur["as_text"]:
            self.page.toPlainText(lambda txt, cur=cur: self._check(cur, txt))
        else:
            self.page.toHtml(lambda html, cur=cur: self._check(cur, html))

    def _check(self, cur, content: str):
        if cur is not self._cur:
            return
        elapsed = time.time() - cur["t0"]
        head = (content or "")[:20000]
        challenged = any(m in head for m in CHALLENGE_MARKERS)
        if challenged:
            if elapsed > 4 and not cur["shown"]:
                cur["shown"] = True
                log(f"HLTV check shown for {cur['url']}")
                self.dialog.show()
                self.dialog.raise_()
                self.dialog.activateWindow()
            if elapsed > 180:
                self._finish(err="Couldn't get past HLTV's Cloudflare check.")
            return
        if "Access denied" in head and len(content) < 20000:
            self._finish(err="HLTV denied access (rate limited?). Try again in a few minutes.")
            return
        ready = cur["as_text"] or (not self._loading and len(content) > 3000) or (elapsed > 15 and len(content) > 3000)
        if ready:
            self._finish(html=content)
        elif elapsed > 90:
            self._finish(err="HLTV page didn't finish loading.")

    def _finish(self, html=None, err=None):
        cur, self._cur = self._cur, None
        if err:
            log(f"HLTV fetch failed: {cur['url'] if cur else '?'}: {err}")
        self.timer.stop()
        if self.dialog.isVisible():
            self.dialog.hide()
        if cur:
            cur["holder"]["html"] = html
            cur["holder"]["err"] = err
            cur["holder"]["event"].set()


def install(parent_widget=None) -> str:
    """Install the WebEngine fetcher into core.hltv. Returns a status string."""
    from core import hltv
    try:
        f = WebFetcher(parent_widget)
    except Exception as e:  # noqa: BLE001  (QtWebEngine missing)
        return f"Qt WebEngine not available ({e}); using plain HTTP for HLTV (may be blocked)."
    hltv.set_fetcher(f.fetch)
    install.fetcher = f
    return "HLTV via built-in browser"
