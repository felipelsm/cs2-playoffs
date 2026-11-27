"""Dialogs: pick format & teams, and inspect / override the auto model."""
from __future__ import annotations

import copy

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
    QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
    QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from core.model import Weights
from core import store
from core.session import FORMATS, TournamentConfig


# =============================================================================
# Teams & format
# =============================================================================
class TeamsDialog(QDialog):
    def __init__(self, session, cfg: TournamentConfig | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Format & teams")
        self.resize(980, 640)
        self.s = session
        self.cfg = copy.deepcopy(cfg or session.cfg)
        self.rank = {t.name: t for t in session.data.ranked_teams()}

        v = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel("Name"))
        self.name_edit = QLineEdit(self.cfg.name)
        top.addWidget(self.name_edit, 1)
        top.addWidget(QLabel("Format"))
        self.fmt = QComboBox()
        self.fmt.addItems(FORMATS)
        self.fmt.setCurrentText(self.cfg.fmt)
        self.fmt.currentTextChanged.connect(self._fmt_changed)
        top.addWidget(self.fmt, 1)
        v.addLayout(top)

        # format options
        self.opts = QHBoxLayout()
        self.final_bo = QComboBox(); self.final_bo.addItems(["Bo3", "Bo5"])
        self.final_bo.setCurrentText(f"Bo{self.cfg.final_bo}")
        self.bo_mode = QComboBox(); self.bo_mode.addItems(["Valve (Bo3 for advance/elim)", "All Bo1", "All Bo3"])
        self.bo_mode.setCurrentIndex({"valve": 0, "bo1": 1, "bo3": 2}[self.cfg.bo_mode])
        self.pairing = QComboBox(); self.pairing.addItems(["Buchholz + Valve table", "Seed only"])
        self.pairing.setCurrentIndex(0 if self.cfg.pairing == "valve" else 1)
        self.wins = QSpinBox(); self.wins.setRange(2, 4); self.wins.setValue(self.cfg.wins)
        self.playoffs = QCheckBox("Playoffs"); self.playoffs.setChecked(self.cfg.playoffs)
        self.bo = QComboBox(); self.bo.addItems(["Bo1", "Bo3"]); self.bo.setCurrentText(f"Bo{self.cfg.bo}")
        self.adv = QSpinBox(); self.adv.setRange(1, 32); self.adv.setValue(self.cfg.advance)
        self.opt_widgets = {}
        for label, w in (("Wins to advance", self.wins), ("Best-of", self.bo_mode), ("Pairing", self.pairing),
                         ("", self.playoffs), ("Matches", self.bo), ("Advance", self.adv), ("Final", self.final_bo)):
            box = QWidget(); h = QHBoxLayout(box); h.setContentsMargins(0, 0, 0, 0)
            if label:
                h.addWidget(QLabel(label))
            h.addWidget(w)
            self.opts.addWidget(box)
            self.opt_widgets[w] = box
        self.opts.addStretch(1)
        v.addLayout(self.opts)

        body = QHBoxLayout()
        # all teams
        left = QVBoxLayout()
        self.search = QLineEdit(); self.search.setPlaceholderText("Search VRS teams...")
        self.search.textChanged.connect(self._filter)
        left.addWidget(self.search)
        self.all_list = QListWidget()
        self.all_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        for t in session.data.ranked_teams():
            it = QListWidgetItem(f"#{t.rank:<4} {t.name}   ({int(t.points)})")
            it.setData(Qt.UserRole, t.name)
            self.all_list.addItem(it)
        self.all_list.itemDoubleClicked.connect(lambda _: self._add())
        left.addWidget(self.all_list)
        body.addLayout(left, 2)

        mid = QVBoxLayout()
        mid.addStretch(1)
        self.target = QComboBox()
        mid.addWidget(self.target)
        for txt, fn in (("Add →", self._add), ("← Remove", self._remove), ("Up", lambda: self._move(-1)),
                        ("Down", lambda: self._move(1)), ("Sort by VRS", self._sort)):
            b = QPushButton(txt); b.clicked.connect(fn); mid.addWidget(b)
        mid.addStretch(1)
        body.addLayout(mid)

        right = QGridLayout()
        self.lists = {}
        for i, key in enumerate(("stage3", "stage2", "stage1", "teams")):
            lab = QLabel({"stage3": "Stage 3 invites (8)", "stage2": "Stage 2 invites (8)",
                          "stage1": "Stage 1 (16)", "teams": "Teams (top = seed 1)"}[key])
            lw = QListWidget()
            lw.setSelectionMode(QAbstractItemView.ExtendedSelection)
            lw.itemDoubleClicked.connect(lambda _it, k=key: self._remove(k))
            for n in getattr(self.cfg, key):
                self._append(lw, n)
            self.lists[key] = (lab, lw)
            right.addWidget(lab, 0, i)
            right.addWidget(lw, 1, i)
        body.addLayout(right, 4)
        v.addLayout(body, 1)

        self.count_lbl = QLabel()
        self.count_lbl.setObjectName("muted")
        v.addWidget(self.count_lbl)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self._fmt_changed(self.fmt.currentText())

    def _append(self, lw, name):
        t = self.rank.get(name)
        it = QListWidgetItem(f"#{t.rank}  {name}" if t else name)
        it.setData(Qt.UserRole, name)
        lw.addItem(it)

    def _names(self, key):
        lw = self.lists[key][1]
        return [lw.item(i).data(Qt.UserRole) for i in range(lw.count())]

    def _major(self):
        return self.fmt.currentText().startswith("Valve Major")

    def _fmt_changed(self, fmt):
        major = self._major()
        for key, (lab, lw) in self.lists.items():
            vis = (key != "teams") if major else (key == "teams")
            lab.setVisible(vis); lw.setVisible(vis)
        self.target.clear()
        if major:
            self.target.addItems(["Stage 1", "Stage 2", "Stage 3"])
            if not self._names("stage1") and self._names("teams"):
                self._split_major(self._names("teams"))
        else:
            self.target.addItems(["Teams"])
            if not self._names("teams") and self._names("stage1"):
                for n in self._names("stage3") + self._names("stage2") + self._names("stage1"):
                    self._append(self.lists["teams"][1], n)
        swiss = fmt == "Swiss + playoffs"
        show = {self.wins: swiss, self.bo_mode: swiss, self.pairing: swiss, self.playoffs: swiss,
                self.bo: fmt in ("Single elimination", "Round robin"), self.adv: fmt == "Round robin",
                self.final_bo: fmt != "Round robin"}
        for w, box in self.opt_widgets.items():
            box.setVisible(show.get(w, True))
        self._count()

    def _split_major(self, names):
        names = sorted(names, key=lambda n: self.rank[n].rank if n in self.rank else 10**6)
        for key, chunk in (("stage3", names[:8]), ("stage2", names[8:16]), ("stage1", names[16:32])):
            lw = self.lists[key][1]
            lw.clear()
            for n in chunk:
                self._append(lw, n)

    def _target_key(self):
        return {"Stage 1": "stage1", "Stage 2": "stage2", "Stage 3": "stage3"}.get(self.target.currentText(), "teams")

    def _all_selected(self):
        keys = ("stage1", "stage2", "stage3") if self._major() else ("teams",)
        return {n for k in keys for n in self._names(k)}

    def _add(self):
        key = self._target_key()
        have = self._all_selected()
        for it in self.all_list.selectedItems():
            n = it.data(Qt.UserRole)
            if n not in have:
                self._append(self.lists[key][1], n)
                have.add(n)
        self._count()

    def _remove(self, key=None):
        keys = [key] if key else list(self.lists)
        for k in keys:
            lw = self.lists[k][1]
            for it in lw.selectedItems():
                lw.takeItem(lw.row(it))
        self._count()

    def _move(self, d):
        for k, (_, lw) in self.lists.items():
            if not lw.isVisible():
                continue
            rows = sorted(lw.row(i) for i in lw.selectedItems())
            if not rows:
                continue
            for r in (rows if d < 0 else reversed(rows)):
                nr = r + d
                if 0 <= nr < lw.count():
                    it = lw.takeItem(r)
                    lw.insertItem(nr, it)
                    it.setSelected(True)

    def _sort(self):
        for k, (_, lw) in self.lists.items():
            names = sorted(self._names(k), key=lambda n: self.rank[n].rank if n in self.rank else 10**6)
            lw.clear()
            for n in names:
                self._append(lw, n)

    def _filter(self, text):
        t = text.lower()
        for i in range(self.all_list.count()):
            it = self.all_list.item(i)
            it.setHidden(t not in it.text().lower())

    def _count(self):
        if self._major():
            c = [len(self._names(k)) for k in ("stage1", "stage2", "stage3")]
            self.count_lbl.setText(f"Stage 1: {c[0]}/16 · Stage 2: {c[1]}/8 · Stage 3: {c[2]}/8")
        else:
            self.count_lbl.setText(f"{len(self._names('teams'))} teams")

    def result_config(self) -> TournamentConfig:
        c = self.cfg
        c.name = self.name_edit.text() or "Custom"
        c.fmt = self.fmt.currentText()
        major = self._major()
        c.stage1 = self._names("stage1") if major else []
        c.stage2 = self._names("stage2") if major else []
        c.stage3 = self._names("stage3") if major else []
        c.teams = [] if major else self._names("teams")
        c.wins = self.wins.value()
        c.bo_mode = ["valve", "bo1", "bo3"][self.bo_mode.currentIndex()]
        c.pairing = "valve" if self.pairing.currentIndex() == 0 else "simple"
        c.playoffs = self.playoffs.isChecked()
        c.bo = int(self.bo.currentText()[2:])
        c.final_bo = int(self.final_bo.currentText()[2:])
        c.advance = self.adv.value()
        return c

    def _accept(self):
        ok, msg = self.result_config().valid()
        if not ok:
            self.count_lbl.setText(f"<span style='color:#e08585'>{msg}</span>")
            return
        self.accept()


# =============================================================================
# Model: auto parameters, weights, chaos, matchup rules
# =============================================================================
WEIGHT_FIELDS = [
    ("w_form", "Last 3 months form (pts)", 0, 500),
    ("w_top", "Vs top 20 (pts)", 0, 500),
    ("w_overperf", "Results vs VRS expectation (pts)", 0, 500),
    ("w_playoff", "Playoff dropoff weight (pts)", 0, 400),
    ("cold_penalty", "Max cold penalty (pts)", 0, 300),
    ("cold_after_days", "Cold after (days idle)", 1, 120),
    ("fatigue_per_match", "Fatigue per extra match (pts)", 0, 60),
    ("fatigue_threshold", "Matches allowed in window", 1, 30),
    ("scale", "Map scale (higher = more upsets)", 100, 4000),
]
CHAOS_FIELDS = [
    ("temp_global", "Whole tournament", 0.25, 4.0),
    ("temp_bo1", "Bo1", 0.25, 4.0),
    ("temp_bo3", "Bo3", 0.25, 4.0),
    ("temp_bo5", "Bo5", 0.25, 4.0),
    ("temp_playoffs", "Playoff stage", 0.25, 4.0),
    ("noise_sd", "Per-tournament uncertainty (pts SD)", 0, 300),
]


class ModelDialog(QDialog):
    def __init__(self, session, parent=None, on_recalibrate=None, run_job=None):
        super().__init__(parent)
        self.run_job = run_job
        self.wants_optimize = False
        self.setWindowTitle("Model, chaos & matchup rules")
        self.resize(1100, 640)
        self.s = session
        self.on_recalibrate = on_recalibrate
        v = QVBoxLayout(self)
        tabs = QTabWidget()
        v.addWidget(tabs, 1)

        # --- team parameters
        w = QWidget(); tv = QVBoxLayout(w)
        info = QLabel("Everything here is filled automatically from the data. The two blue columns are yours. "
                      "Manual: add or subtract rating points for news the data can't see (roster change, stand-in). "
                      "Team temp: chaos multiplier for every match this team plays (1 = normal, 1.5 = more upsets, "
                      "0.8 = steadier). When both teams have one, they multiply.")
        info.setWordWrap(True); info.setObjectName("muted")
        tv.addWidget(info)
        self.param_tbl = QTableWidget()
        self.param_tbl.verticalHeader().setVisible(False)
        tv.addWidget(self.param_tbl)
        tabs.addTab(w, "Team parameters (auto)")
        self._fill_params()

        # --- weights
        w = QWidget(); fv = QVBoxLayout(w)
        note = QLabel(session.weights.calib_note or "Using defaults.")
        note.setWordWrap(True); note.setObjectName("muted")
        fv.addWidget(note)
        form = QFormLayout()
        self.spins = {}
        for key, label, lo, hi in WEIGHT_FIELDS:
            sp = QDoubleSpinBox(); sp.setRange(lo, hi); sp.setDecimals(1)
            sp.setValue(float(getattr(session.weights, key)))
            auto = getattr(session.auto_weights, key)
            sp.setToolTip(f"Auto value: {auto:.1f}")
            form.addRow(f"{label}   (auto {auto:.0f})", sp)
            self.spins[key] = sp
        fv.addLayout(form)
        h = QHBoxLayout()
        b = QPushButton("Reset to auto values"); b.clicked.connect(self._reset_auto); h.addWidget(b)
        b2 = QPushButton("Re-run auto calibration"); b2.clicked.connect(self._recal); h.addWidget(b2)
        h.addStretch(1)
        fv.addLayout(h)
        h2 = QHBoxLayout()
        b3 = QPushButton("Optimize with backtests…"); b3.setObjectName("primary")
        b3.setToolTip("Tune these parameters on real past events and check them on events they weren't tuned on")
        b3.clicked.connect(self._optimize); b3.setEnabled(run_job is not None)
        h2.addWidget(b3)
        if store.load_defaults():
            b4 = QPushButton("Forget optimized defaults"); b4.clicked.connect(self._forget_defaults)
            h2.addWidget(b4)
        h2.addStretch(1)
        fv.addLayout(h2)
        fv.addStretch(1)
        tabs.addTab(w, "Weights")

        # --- chaos
        w = QWidget(); cv = QVBoxLayout(w)
        ci = QLabel("Temperature multiplies the map scale: 1.0 is neutral, 2.0 is twice as chaotic, "
                    "below 1 makes favorites safer. Bo1 > Bo3 > Bo5 by default.")
        ci.setWordWrap(True); ci.setObjectName("muted")
        cv.addWidget(ci)
        cf = QFormLayout()
        for key, label, lo, hi in CHAOS_FIELDS:
            sp = QDoubleSpinBox(); sp.setRange(lo, hi); sp.setSingleStep(0.05 if hi < 10 else 5)
            sp.setDecimals(2 if hi < 10 else 0)
            sp.setValue(float(getattr(session.weights, key)))
            cf.addRow(label, sp)
            self.spins[key] = sp
        cv.addLayout(cf)
        cv.addStretch(1)
        tabs.addTab(w, "Chaos (temperature)")

        # --- matchup rules
        w = QWidget(); rv = QVBoxLayout(w)
        ri = QLabel("Applies every time these two teams meet. Temperature is optional; "
                    "'Always wins' forces the result (e.g. Team A always beats Team B).")
        ri.setWordWrap(True); ri.setObjectName("muted")
        rv.addWidget(ri)
        self.rule_tbl = QTableWidget(0, 4)
        self.rule_tbl.setHorizontalHeaderLabels(["Team A", "Team B", "Temperature", "Always wins"])
        self.rule_tbl.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        rv.addWidget(self.rule_tbl)
        h = QHBoxLayout()
        ba = QPushButton("Add rule"); ba.clicked.connect(lambda: self._add_rule({})); h.addWidget(ba)
        br = QPushButton("Remove selected"); br.clicked.connect(self._del_rule); h.addWidget(br)
        h.addStretch(1)
        rv.addLayout(h)
        for r in session.pair_rules_named:
            self._add_rule(r)
        tabs.addTab(w, "Matchup rules")

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._apply)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

    def _fill_params(self):
        rows = sorted(self.s.breakdown.values(), key=lambda r: -r["Rating"])
        if not rows:
            return
        keys = list(rows[0].keys())
        cols = ["Team", "Manual", "Team temp"] + [k for k in keys if k not in ("Team", "Manual")]
        self.param_tbl.setColumnCount(len(cols))
        self.param_tbl.setRowCount(len(rows))
        self.param_tbl.setHorizontalHeaderLabels(cols)
        for r, row in enumerate(rows):
            for c, k in enumerate(cols):
                val = self.s.team_temp.get(row["Team"], 1.0) if k == "Team temp" else row[k]
                it = QTableWidgetItem(f"{val:g}" if k == "Team temp" else str(val))
                if k not in ("Manual", "Team temp"):
                    it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                else:
                    it.setBackground(QColor("#2c3f66"))
                    it.setToolTip("Double-click to edit")
                self.param_tbl.setItem(r, c, it)
        self.param_tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.param_cols = cols

    def _optimize(self):
        """Keep what's on this page, close it, and let the main window open the Optimize window."""
        self.wants_optimize = True
        self._apply()

    def _forget_defaults(self):
        store.clear_defaults()
        self.sender().setEnabled(False)
        self.sender().setText("Optimized defaults removed (re-run calibration or restart to reset)")

    def _reset_auto(self):
        for key, sp in self.spins.items():
            if any(key == k for k, *_ in WEIGHT_FIELDS):
                sp.setValue(float(getattr(self.s.auto_weights, key)))

    def _recal(self):
        if self.on_recalibrate:
            self.on_recalibrate()
        self.reject()

    def _combo(self, value=""):
        cb = QComboBox()
        cb.addItems([""] + self.s.names)
        cb.setCurrentText(value or "")
        return cb

    def _add_rule(self, r: dict):
        row = self.rule_tbl.rowCount()
        self.rule_tbl.insertRow(row)
        self.rule_tbl.setCellWidget(row, 0, self._combo(r.get("a")))
        self.rule_tbl.setCellWidget(row, 1, self._combo(r.get("b")))
        t = QDoubleSpinBox(); t.setRange(0, 4); t.setSingleStep(0.05); t.setSpecialValueText("normal")
        t.setValue(float(r.get("temp") or 0))
        self.rule_tbl.setCellWidget(row, 2, t)
        w = QComboBox(); w.addItems(["(random)", "Team A", "Team B"])
        if r.get("winner") and r.get("winner") == r.get("a"):
            w.setCurrentIndex(1)
        elif r.get("winner") and r.get("winner") == r.get("b"):
            w.setCurrentIndex(2)
        self.rule_tbl.setCellWidget(row, 3, w)

    def _del_rule(self):
        rows = sorted({i.row() for i in self.rule_tbl.selectedIndexes()}, reverse=True)
        if not rows and self.rule_tbl.rowCount():
            rows = [self.rule_tbl.currentRow() if self.rule_tbl.currentRow() >= 0 else self.rule_tbl.rowCount() - 1]
        for r in rows:
            self.rule_tbl.removeRow(r)

    def _apply(self):
        w = self.s.weights
        for key, sp in self.spins.items():
            cur = getattr(w, key)
            setattr(w, key, type(cur)(sp.value()) if isinstance(cur, int) else sp.value())
        # manual adjustments
        if hasattr(self, "param_cols"):
            ci, mi = self.param_cols.index("Team"), self.param_cols.index("Manual")
            ti = self.param_cols.index("Team temp")
            for r in range(self.param_tbl.rowCount()):
                team = self.param_tbl.item(r, ci).text()
                try:
                    self.s.manual[team] = float(self.param_tbl.item(r, mi).text())
                except (ValueError, AttributeError):
                    pass
                try:
                    t = float(self.param_tbl.item(r, ti).text())
                    if 0.1 <= t <= 5:
                        if abs(t - 1.0) < 1e-9:
                            self.s.team_temp.pop(team, None)
                        else:
                            self.s.team_temp[team] = t
                except (ValueError, AttributeError):
                    pass
        rules = []
        for r in range(self.rule_tbl.rowCount()):
            a = self.rule_tbl.cellWidget(r, 0).currentText()
            b = self.rule_tbl.cellWidget(r, 1).currentText()
            temp = self.rule_tbl.cellWidget(r, 2).value() or None
            wi = self.rule_tbl.cellWidget(r, 3).currentIndex()
            if a and b and a != b:
                rules.append({"a": a, "b": b, "temp": temp, "winner": {1: a, 2: b}.get(wi)})
        self.s.pair_rules_named = rules
        self.s.recompute()
        self.accept()
