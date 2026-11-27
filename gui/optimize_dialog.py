"""'Optimize with backtests' dialog: fit the model's parameters on past events."""
from __future__ import annotations

import datetime as dt

from PySide6.QtCore import QDate, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QDialog, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QProgressBar,
    QPushButton, QRadioButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from core import hltv, optimize, store
from core.session import Session
from .browse import PRIZES
from .style import style_date_edit


OPTIONS = [("current", "Current settings"), ("vrs", "VRS only"), ("tuned", "VRS + extra factors")]


class OptimizeDialog(QDialog):
    applied = Signal(dict)     # Weights fields -> values

    def __init__(self, run_job, weights, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Optimize parameters with backtests")
        self.resize(980, 700)
        self.run_job = run_job
        self.weights = weights
        self.result = None
        self.running = False
        v = QVBoxLayout(self)

        intro = QLabel(
            "Compares three options on real past events: your current settings, VRS points only (just the "
            "scale and temperatures tuned), and VRS plus the extra factors. Each option is always scored on "
            "events it never saw: it learns from older events and predicts the next ones, several times "
            "forward in time. The option that predicted best is recommended; on a near tie, VRS only wins.")
        intro.setWordWrap(True); intro.setObjectName("muted")
        v.addWidget(intro)

        h = QHBoxLayout()
        self.n = QSpinBox(); self.n.setRange(5, 80); self.n.setValue(25)
        self.kind = QComboBox(); self.kind.addItems(list(hltv.ARCHIVE_TYPES)); self.kind.setCurrentText("International LANs")
        self.prize = QComboBox(); self.prize.addItems([p for p, _ in PRIZES]); self.prize.setCurrentIndex(2)
        self.end = QDateEdit(QDate.currentDate()); self.end.setCalendarPopup(True)
        try:
            style_date_edit(self.end)
        except Exception:  # noqa: BLE001
            pass
        for lab, wd in (("Last", self.n), ("events of type", self.kind), ("prize", self.prize),
                        ("ending before", self.end)):
            h.addWidget(QLabel(lab)); h.addWidget(wd)
        h.addStretch(1)
        v.addLayout(h)

        h = QHBoxLayout()
        self.go = QPushButton("Run optimization"); self.go.setObjectName("primary"); self.go.clicked.connect(self._run)
        h.addWidget(self.go)
        self.bar = QProgressBar(); self.bar.setRange(0, 100); self.bar.setValue(0); self.bar.setFormat("Not run yet")
        h.addWidget(self.bar, 1)
        v.addLayout(h)
        self.status = QLabel(""); self.status.setObjectName("muted"); self.status.setWordWrap(True)
        self.status.setMinimumHeight(48)
        v.addWidget(self.status)

        grid = QGridLayout()
        self.cards = {}
        self.pick = {}
        for i, (k, label) in enumerate(OPTIONS):
            t = QLabel(label); t.setObjectName("muted")
            val = QLabel("-"); val.setObjectName("h1")
            rb = QRadioButton("Use this"); rb.setEnabled(False)
            grid.addWidget(t, 0, i); grid.addWidget(val, 1, i); grid.addWidget(rb, 2, i)
            self.cards[k], self.pick[k] = val, rb
        v.addLayout(grid)
        expl = QLabel("Scores on unseen events: 100 × (1 − Brier / 0.25). 0 = coin flip, 100 = perfect. "
                      "CS is close to a coin flip, so real scores are small; differences under ~0.5 are noise.")
        expl.setWordWrap(True); expl.setObjectName("muted")
        v.addWidget(expl)

        self.tbl = QTableWidget(0, 4)
        self.tbl.setHorizontalHeaderLabels(["Parameter"] + [lab for _, lab in OPTIONS])
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        v.addWidget(self.tbl, 1)
        self.ev_lbl = QLabel(""); self.ev_lbl.setObjectName("muted"); self.ev_lbl.setWordWrap(True)
        v.addWidget(self.ev_lbl)

        h = QHBoxLayout()
        self.as_default = QCheckBox("Also make these the defaults for every tournament")
        self.as_default.setChecked(True)
        h.addWidget(self.as_default)
        h.addStretch(1)
        self.apply_btn = QPushButton("Apply"); self.apply_btn.setObjectName("primary")
        self.apply_btn.setEnabled(False); self.apply_btn.clicked.connect(self._apply)
        h.addWidget(self.apply_btn)
        close = QPushButton("Close"); close.clicked.connect(self.reject); h.addWidget(close)
        v.addLayout(h)

    # ------------------------------------------------------------------
    def _run(self):
        if self.running:
            return
        self.running = True
        self.go.setEnabled(False)
        self.apply_btn.setEnabled(False)
        self.bar.setValue(0); self.bar.setFormat("%p%")
        n = self.n.value()
        end = self.end.date().toPython()
        start = (end - dt.timedelta(days=900)).isoformat()
        kind, prize = self.kind.currentText(), PRIZES[self.prize.currentIndex()][1]
        weights = self.weights

        def job(progress=None):
            progress(("msg", "Finding past events on HLTV…"))
            evs = hltv.archive_events(start, end.isoformat(), kind, prize, want=n + 5)[:n]
            evs = [e for e in evs if (e.start or e.end) >= "2024-01-01"]    # VRS data starts in 2024
            if len(evs) < 3:
                raise RuntimeError("Not enough past events matched those filters (need at least 3).")
            return optimize.run(Session, weights, evs,
                                progress=lambda m: progress(("msg", m)),
                                frac=lambda x: progress(("frac", x)))

        self.run_job(job, on_done=self._done, on_progress=self._progress, on_error=self._failed)

    def _progress(self, p):
        kind, val = p
        if kind == "frac":
            self.bar.setValue(int(val * 100))
        else:
            self.status.setText(str(val))

    def _failed(self, msg):
        self.running = False
        self.go.setEnabled(True)
        self.bar.setFormat("Failed")
        self.status.setText(f"Couldn't finish: {msg}")

    def _done(self, res: optimize.OptimizeResult):
        self.running = False
        self.go.setEnabled(True)
        self.result = res
        self.bar.setValue(100); self.bar.setFormat("Complete")
        for k, _ in OPTIONS:
            m = res.cv.get(k) or {}
            txt = "-" if not m else f"{m['match_score']:.1f}"
            if k == res.recommended:
                txt = f"<span style='color:#7fd6a0'>{txt} ✓</span>"
            self.cards[k].setText(txt)
            self.pick[k].setEnabled(True)
        self.pick[res.recommended].setChecked(True)
        names = dict(OPTIONS)
        m = res.cv.get(res.recommended) or {}
        self.status.setText(
            f"Scored on {res.test_events} events none of the options had seen ({m.get('matches', 0)} matches), "
            f"after learning from the events before each one. Recommended: {names[res.recommended]}. "
            f"Favorite won {100 * m.get('accuracy', 0):.0f}% of those matches. "
            f"Values below are refit on all {res.n_matches} matches.")
        self.tbl.setRowCount(len(optimize.PARAMS))
        for r, k in enumerate(optimize.PARAMS):
            fmt = "{:.2f}" if k.startswith("temp") else "{:.0f}"
            self.tbl.setItem(r, 0, QTableWidgetItem(optimize.LABELS[k]))
            for c, (opt, _) in enumerate(OPTIONS, start=1):
                self.tbl.setItem(r, c, QTableWidgetItem(fmt.format(res.candidates[opt][k])))
        skipped = [e for e in res.events if e.status != "ok"]
        used = [e for e in res.events if e.status == "ok"]
        txt = f"Events used ({len(used)}): " + ", ".join(e.name for e in used)
        if skipped:
            txt += f"\nSkipped ({len(skipped)}): " + "; ".join(f"{e.name} ({e.status})" for e in skipped)
        self.ev_lbl.setText(txt)
        self.apply_btn.setEnabled(True)

    def _chosen(self) -> str:
        return next((k for k, rb in self.pick.items() if rb.isChecked()), self.result.recommended)

    def _apply(self):
        if not self.result:
            return
        k = self._chosen()
        values = optimize.to_weights_dict(self.result.candidates[k])
        if self.as_default.isChecked():
            sc = (self.result.cv.get(k) or {}).get("match_score", 0)
            store.save_defaults(values, note=f"{dict(OPTIONS)[k]}, tuned on {len(self.result.events)} past events "
                                            f"({dt.date.today()}, score {sc:.1f} on unseen events)")
        self.applied.emit(values)
        self.accept()
