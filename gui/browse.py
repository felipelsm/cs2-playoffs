"""Tournament browser (upcoming + past) and backtest dialog."""
from __future__ import annotations

import datetime as dt

import pandas as pd
from PySide6.QtCore import Qt, QDate, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDateEdit, QDialog, QFileDialog, QGridLayout, QHBoxLayout, QHeaderView,
    QLabel, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from core import hltv
from .results import fill_table, make_table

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
        self.kind = QComboBox(); self.kind.addItems(list(hltv.ARCHIVE_TYPES)); self.kind.setCurrentText("International LANs")
        self.prize = QComboBox(); self.prize.addItems([p for p, _ in PRIZES]); self.prize.setCurrentIndex(3)
        for lab, wd in (("From", self.d_from), ("To", self.d_to), ("Type", self.kind), ("Prize", self.prize)):
            h.addWidget(QLabel(lab)); h.addWidget(wd)
        b = QPushButton("Search"); b.setObjectName("primary"); b.clicked.connect(self._load_past); h.addWidget(b)
        h.addStretch(1)
        pv.addLayout(h)
        note = QLabel("Valve's VRS data starts in 2024, so earlier events can't be rated.")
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
        self.tabs.currentChanged.connect(lambda i: self.bt_btn.setVisible(i == 1))
        self.bt_btn.setVisible(False)

    def _load_up(self):
        self.status.setText("Loading upcoming events from HLTV…")
        self.run_job(lambda progress=None: hltv.upcoming_events(), on_done=self._up_done)

    def _up_done(self, evs):
        self.up_events = evs
        _fill_events(self.up_tbl, evs)
        self.status.setText(f"{len(evs)} events")

    def _load_past(self):
        a = self.d_from.date().toString("yyyy-MM-dd")
        b = self.d_to.date().toString("yyyy-MM-dd")
        kind, prize = self.kind.currentText(), PRIZES[self.prize.currentIndex()][1]
        self.status.setText("Searching HLTV's event archive…")
        self.run_job(lambda progress=None: hltv.archive_events(a, b, kind, prize, pages=3), on_done=self._past_done)

    def _past_done(self, evs):
        self.past_events = evs
        _fill_events(self.past_tbl, evs)
        self.status.setText(f"{len(evs)} past events")

    def _open(self, events, row):
        if 0 <= row < len(events):
            self.chosen.emit(events[row])
            self.accept()

    def _open_selected(self):
        if self.tabs.currentIndex() == 0:
            self._open(self.up_events, self.up_tbl.currentRow())
        else:
            self._open(self.past_events, self.past_tbl.currentRow())

    def _backtest(self):
        if self.past_events:
            self.backtest_requested.emit(list(self.past_events))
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
            events_fn = lambda: hltv.archive_events(start, end.isoformat(), kind, prize, pages=4)[:n]  # noqa: E731
        self.prog.setText("Starting…")
        self.start_backtest(events_fn, sims, self._progress, self._done)

    def _progress(self, msg):
        self.prog.setText(str(msg))

    def _done(self, res):
        self.go.setEnabled(True)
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
