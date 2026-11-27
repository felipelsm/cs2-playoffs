"""Tournament browser (upcoming + past) and backtest dialog."""
from __future__ import annotations

import datetime as dt

import pandas as pd
from PySide6.QtCore import Qt, QDate, Signal
import re

from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDateEdit, QDialog, QFileDialog, QGridLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QProgressBar, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget,
    QVBoxLayout, QWidget,
)
from .style import style_date_edit

from core import hltv
from .results import fill_table, make_table
from .busy import BusyOverlay

PRIZES = [("Any prize", 0), ("$100k+", 100000), ("$250k+", 250000), ("$500k+", 500000), ("$1M+", 1000000)]


def _events_table() -> QTableWidget:
    t = QTableWidget(0, 5)
    t.setHorizontalHeaderLabels(["Event", "Start", "End", "Prize", "Teams"])
    t.verticalHeader().setVisible(False)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    t.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
    t.setAlternatingRowColors(True)
    return t


def _fill_events(t: QTableWidget, events):
    t.setRowCount(len(events))
    for r, e in enumerate(events):
        star = "★ " if e.featured and not e.past else ""
        for c, v in enumerate([star + e.name, e.start, e.end, e.prize, e.teams_count]):
            it = QTableWidgetItem(v)
            it.setData(Qt.UserRole, r)
            t.setItem(r, c, it)


class BrowseDialog(QDialog):
    """Pick an upcoming or past event. `chosen` carries the hltv.Event."""
    chosen = Signal(object)
    backtest_requested = Signal(object)

    def __init__(self, run_job, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Tournaments")
        self.resize(980, 620)
        self.run_job = run_job
        self.up_events, self.past_events = [], []
        v = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setPlaceholderText("Search event names (e.g. Major, IEM, BLAST, Cologne)…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self._search_enter)
        v.addWidget(self.search)
        self.tabs = QTabWidget()
        v.addWidget(self.tabs, 1)

        # upcoming
        w = QWidget(); uv = QVBoxLayout(w)
        h = QHBoxLayout()
        b = QPushButton("Load upcoming events"); b.clicked.connect(self._load_up); h.addWidget(b)
        h.addStretch(1)
        uv.addLayout(h)
        self.up_tbl = _events_table()
        self.up_tbl.cellDoubleClicked.connect(lambda r, c: self._open(self.up_events, r))
        uv.addWidget(self.up_tbl)
        self.tabs.addTab(w, "Upcoming / ongoing")

        # past
        w = QWidget(); pv = QVBoxLayout(w)
        h = QHBoxLayout()
        self.d_from = QDateEdit(QDate.currentDate().addMonths(-12)); self.d_from.setCalendarPopup(True)
        self.d_to = QDateEdit(QDate.currentDate()); self.d_to.setCalendarPopup(True)
        style_date_edit(self.d_from); style_date_edit(self.d_to)
        self.kind = QComboBox(); self.kind.addItems(list(hltv.ARCHIVE_TYPES)); self.kind.setCurrentText("International LANs")
        self.prize = QComboBox(); self.prize.addItems([p for p, _ in PRIZES]); self.prize.setCurrentIndex(3)
        for lab, wd in (("From", self.d_from), ("To", self.d_to), ("Type", self.kind), ("Prize", self.prize)):
            h.addWidget(QLabel(lab)); h.addWidget(wd)
        b = QPushButton("Search"); b.setObjectName("primary"); b.clicked.connect(self._load_past); h.addWidget(b)
        h.addStretch(1)
        pv.addLayout(h)
        note = QLabel("Valve's VRS data starts in 2024, so earlier events can't be rated. "
                      "The search box filters what's loaded; widen the dates or prize filter to find more.")
        note.setObjectName("muted")
        pv.addWidget(note)
        self.past_tbl = _events_table()
        self.past_tbl.cellDoubleClicked.connect(lambda r, c: self._open(self.past_events, r))
        pv.addWidget(self.past_tbl)
        self.tabs.addTab(w, "Past")

        h = QHBoxLayout()
        self.status = QLabel(""); self.status.setObjectName("muted")
        h.addWidget(self.status, 1)
        self.bt_btn = QPushButton("Backtest these…"); self.bt_btn.clicked.connect(self._backtest)
        h.addWidget(self.bt_btn)
        ob = QPushButton("Open selected"); ob.setObjectName("primary"); ob.clicked.connect(self._open_selected)
        h.addWidget(ob)
        cb = QPushButton("Close"); cb.clicked.connect(self.reject); h.addWidget(cb)
        v.addLayout(h)
        self.tabs.currentChanged.connect(lambda i: (self.bt_btn.setVisible(i == 1), self._filter(self.search.text())))
        self.bt_btn.setVisible(False)
        self.busy = BusyOverlay(self.tabs)

    def _err(self, msg):
        self.busy.stop()
        self.status.setText(f"Couldn't load: {msg}")

    def _load_up(self):
        self.status.setText("Loading upcoming events from HLTV…")
        self.busy.start("Loading upcoming events from HLTV…")
        self.run_job(lambda progress=None: hltv.upcoming_events(), on_done=self._up_done, on_error=self._err)

    def _up_done(self, evs):
        self.busy.stop()
        self.up_events = evs
        _fill_events(self.up_tbl, evs)
        self._filter(self.search.text())

    def _load_past(self):
        a = self.d_from.date().toString("yyyy-MM-dd")
        b = self.d_to.date().toString("yyyy-MM-dd")
        kind, prize = self.kind.currentText(), PRIZES[self.prize.currentIndex()][1]
        self.status.setText("Searching HLTV's event archive…")
        self.busy.start("Searching HLTV's event archive…")
        self.run_job(lambda progress=None: hltv.archive_events(a, b, kind, prize, progress=progress),
                     on_done=self._past_done, on_progress=self._loading_msg,
                     on_error=self._err)

    def _loading_msg(self, msg):
        self.status.setText(str(msg))
        self.busy.set_message(str(msg))

    def _past_done(self, evs):
        self.busy.stop()
        self.past_events = evs
        _fill_events(self.past_tbl, evs)
        self._filter(self.search.text())

    def _filter(self, text):
        words = [w for w in re.split(r"\s+", text.lower()) if w]
        shown = {}
        for name, tbl in (("up", self.up_tbl), ("past", self.past_tbl)):
            n = 0
            for r in range(tbl.rowCount()):
                it = tbl.item(r, 0)
                ok = all(w in it.text().lower() for w in words) if it else True
                tbl.setRowHidden(r, not ok)
                n += ok
            shown[name] = n
        tot_up, tot_past = self.up_tbl.rowCount(), self.past_tbl.rowCount()
        if self.tabs.currentIndex() == 0:
            self.status.setText(f"{shown['up']} of {tot_up} upcoming events" if tot_up else "")
        else:
            self.status.setText(f"{shown['past']} of {tot_past} past events" if tot_past else "")

    def _search_enter(self):
        # Enter on the Past tab with nothing loaded yet runs the archive search
        if self.tabs.currentIndex() == 1 and not self.past_events:
            self._load_past()
        elif self.tabs.currentIndex() == 0 and not self.up_events:
            self._load_up()

    def _visible(self, events, tbl):
        return [events[r] for r in range(tbl.rowCount()) if not tbl.isRowHidden(r) and r < len(events)]

    def _open(self, events, row):
        if 0 <= row < len(events):
            self.chosen.emit(events[row])
            self.accept()

    def _open_selected(self):
        tbl = self.up_tbl if self.tabs.currentIndex() == 0 else self.past_tbl
        if tbl.currentRow() < 0 or tbl.isRowHidden(tbl.currentRow()):
            evs = self._visible(self.up_events if tbl is self.up_tbl else self.past_events, tbl)
            if len(evs) == 1:
                self.chosen.emit(evs[0]); self.accept()
            return
        if self.tabs.currentIndex() == 0:
            self._open(self.up_events, self.up_tbl.currentRow())
        else:
            self._open(self.past_events, self.past_tbl.currentRow())

    def _backtest(self):
        evs = self._visible(self.past_events, self.past_tbl)
        if evs:
            self.backtest_requested.emit(evs)
            self.accept()


# =============================================================================
class BacktestDialog(QDialog):
    def __init__(self, run_job, start_backtest, events=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Backtest: how good are the predictions?")
        self.resize(1150, 720)
        self.run_job = run_job
        self.start_backtest = start_backtest
        self.given = events
        self.per_event = None
        v = QVBoxLayout(self)

        h = QHBoxLayout()
        self.n = QSpinBox(); self.n.setRange(1, 60); self.n.setValue(10)
        self.kind = QComboBox(); self.kind.addItems(list(hltv.ARCHIVE_TYPES)); self.kind.setCurrentText("International LANs")
        self.prize = QComboBox(); self.prize.addItems([p for p, _ in PRIZES]); self.prize.setCurrentIndex(3)
        self.end = QDateEdit(QDate.currentDate()); self.end.setCalendarPopup(True)
        style_date_edit(self.end)
        self.sims = QComboBox(); self.sims.addItems(["1,000", "2,000", "5,000"]); self.sims.setCurrentIndex(1)
        for lab, wd in (("Last", self.n), ("events of type", self.kind), ("prize", self.prize),
                        ("ending before", self.end), ("sims/event", self.sims)):
            h.addWidget(QLabel(lab)); h.addWidget(wd)
        self.go = QPushButton("Run backtest"); self.go.setObjectName("primary"); self.go.clicked.connect(self._run)
        h.addWidget(self.go)
        h.addStretch(1)
        v.addLayout(h)
        if events:
            self.n.setValue(min(len(events), 60))
            info = QLabel(f"Using the {len(events)} events from your search (most recent first).")
            info.setObjectName("muted")
            v.addWidget(info)

        ph = QHBoxLayout()
        self.bar = QProgressBar(); self.bar.setRange(0, 1000); self.bar.setValue(0); self.bar.setTextVisible(True)
        self.bar.setFormat("%p%")
        ph.addWidget(self.bar, 1)
        v.addLayout(ph)
        self.prog = QLabel("")
        self.prog.setObjectName("muted")
        v.addWidget(self.prog)

        grid = QGridLayout()
        self.cards = {}
        for i, (k, label) in enumerate([("quality", "Quality score"), ("match", "Match score"),
                                        ("vrs", "VRS-only match score"), ("acc", "Favorite won"),
                                        ("spear", "Placement score"), ("champ", "Avg champion odds")]):
            t = QLabel(label); t.setObjectName("muted")
            val = QLabel("-"); val.setObjectName("h1")
            grid.addWidget(t, 0, i); grid.addWidget(val, 1, i)
            self.cards[k] = val
        v.addLayout(grid)
        expl = QLabel(
            "Match score = 100 × (1 − Brier / 0.25): 0 is a coin flip, 100 is perfect. "
            "Placement score = 100 × rank correlation between predicted and real final placings. "
            "Quality score = average of the two. Ratings come from the VRS snapshot before each event, "
            "but the model weights were fitted on the last few months, so recent events are partly in-sample.")
        expl.setWordWrap(True); expl.setObjectName("muted")
        v.addWidget(expl)

        self.tbl = make_table()
        v.addWidget(self.tbl, 1)
        h = QHBoxLayout()
        h.addStretch(1)
        self.exp_btn = QPushButton("Export CSV"); self.exp_btn.clicked.connect(self._export); self.exp_btn.setEnabled(False)
        h.addWidget(self.exp_btn)
        cb = QPushButton("Close"); cb.clicked.connect(self.close); h.addWidget(cb)
        v.addLayout(h)

    def _run(self):
        self.go.setEnabled(False)
        n = self.n.value()
        sims = int(self.sims.currentText().replace(",", ""))
        if self.given:
            events_fn = lambda: self.given[:n]  # noqa: E731
        else:
            end = self.end.date().toPython()
            start = (end - dt.timedelta(days=730)).isoformat()
            kind, prize = self.kind.currentText(), PRIZES[self.prize.currentIndex()][1]
            events_fn = lambda: hltv.archive_events(start, end.isoformat(), kind, prize, want=n + 5)[:n]  # noqa: E731
        self.prog.setText("Starting…")
        self.bar.setValue(0)
        self.start_backtest(events_fn, sims, self._progress, self._done)

    STEPS = (("reading HLTV event page", 0.10), ("reading results", 0.30), ("match histories", 0.50),
             ("simulating", 0.80), ("done", 1.0))

    def _progress(self, msg):
        msg = str(msg)
        self.prog.setText(msg)
        m = re.match(r"\[(\d+)/(\d+)\]", msg)
        if m:
            i, n = int(m.group(1)), int(m.group(2))
            if msg.endswith("done"):
                val = 1000
            else:
                frac = next((f for key, f in self.STEPS if key in msg), 0.02)
                val = int(1000 * ((i - 1) + frac) / max(1, n))
            self.bar.setValue(max(self.bar.value(), min(1000, val)))
            self.bar.setFormat(f"%p%   ·   event {min(i, n)} of {n}")
        elif msg.startswith("Stopped"):
            self.bar.setFormat("stopped")

    def _done(self, res):
        self.go.setEnabled(True)
        self.bar.setValue(1000)
        self.bar.setFormat("done")
        per_event, pooled, s = res
        self.per_event = per_event
        fmt = lambda x, f="{:.1f}": "-" if x is None else f.format(x)  # noqa: E731
        self.cards["quality"].setText(fmt(s.get("quality")))
        self.cards["match"].setText(fmt(s.get("match_score")))
        self.cards["vrs"].setText(fmt(s.get("vrs_match_score")))
        self.cards["acc"].setText(fmt(None if s.get("accuracy") is None else 100 * s["accuracy"], "{:.1f}%"))
        self.cards["spear"].setText(fmt(s.get("placement_score")))
        self.cards["champ"].setText(fmt(None if s.get("champion_prob") is None else 100 * s["champion_prob"], "{:.1f}%"))
        self.prog.setText(f"{s.get('events', 0)} events · {s.get('matches', 0)} matches evaluated")
        show = per_event.copy()
        for c in ("Accuracy", "Champion odds"):
            if c in show:
                show[c] = show[c].astype(float)
        fill_table(self.tbl, show, [c for c in ("Accuracy", "Champion odds") if c in show])
        self.exp_btn.setEnabled(True)

    def _export(self):
        if self.per_event is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export backtest", "backtest.csv", "CSV (*.csv)")
        if path:
            self.per_event.to_csv(path, index=False)
