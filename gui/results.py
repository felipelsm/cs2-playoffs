"""Monte Carlo results: stage odds, placements/expected outcome, team view."""
from __future__ import annotations

import pandas as pd
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QBrush
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QTableWidget,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from core.tournaments import expected_outcome, expected_swiss_table

NON_PROB = {"Team", "Exp. record", "Most likely", "Exp. rank", "Expected place", "Most likely finish",
            "Place", "Most likely record", "Expected W", "Expected L"}


def heat(p: float) -> QBrush:
    a = int(30 + 170 * max(0.0, min(1.0, p)))
    return QBrush(QColor(47, 125, 79, a))


def fill_table(tbl: QTableWidget, df: pd.DataFrame, prob_cols: list[str] | None = None):
    tbl.setSortingEnabled(False)
    tbl.clear()
    tbl.setRowCount(len(df))
    tbl.setColumnCount(len(df.columns))
    tbl.setHorizontalHeaderLabels([str(c) for c in df.columns])
    prob_cols = prob_cols if prob_cols is not None else [c for c in df.columns if c not in NON_PROB
                                                       and pd.api.types.is_float_dtype(df[c])]
    for r, (_, row) in enumerate(df.iterrows()):
        for c, col in enumerate(df.columns):
            v = row[col]
            if col in prob_cols:
                it = QTableWidgetItem()
                it.setData(Qt.DisplayRole, round(float(v) * 100, 1))
                it.setText(f"{float(v) * 100:.1f}%")
                it.setData(Qt.UserRole, float(v))
                it.setBackground(heat(float(v)))
                it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            elif isinstance(v, float):
                it = QTableWidgetItem()
                it.setData(Qt.DisplayRole, round(v, 2))
                it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            else:
                it = QTableWidgetItem(str(v))
            it.setFlags(it.flags() & ~Qt.ItemIsEditable)
            tbl.setItem(r, c, it)
    tbl.setSortingEnabled(True)
    hh = tbl.horizontalHeader()
    hh.setSectionResizeMode(QHeaderView.ResizeToContents)
    hh.setStretchLastSection(True)


def make_table() -> QTableWidget:
    t = QTableWidget()
    t.setAlternatingRowColors(True)
    t.verticalHeader().setVisible(False)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    return t


def place_name(lab: str) -> str:
    return f"#{lab}" if lab and lab[0].isdigit() else lab


class ResultsPanel(QTabWidget):
    team_selected = Signal(str)

    def __init__(self):
        super().__init__()
        self.res = None
        self.session = None

        # stage odds
        w = QWidget()
        v = QVBoxLayout(w)
        top = QHBoxLayout()
        top.addWidget(QLabel("Stage"))
        self.stage_box = QComboBox()
        self.stage_box.currentTextChanged.connect(self._show_stage)
        top.addWidget(self.stage_box, 1)
        v.addLayout(top)
        self.stage_tbl = make_table()
        self.stage_tbl.cellDoubleClicked.connect(lambda r, c: self._open_team(self.stage_tbl, r))
        v.addWidget(self.stage_tbl, 3)
        self.swiss_lbl = QLabel("Expected Swiss table: record slots filled by expected wins. Later Major stages use "
                                "the 16 teams most likely to get there, and their chances if they do.")
        self.swiss_lbl.setWordWrap(True)
        self.swiss_lbl.setObjectName("muted")
        v.addWidget(self.swiss_lbl)
        self.swiss_tbl = make_table()
        v.addWidget(self.swiss_tbl, 2)
        self.addTab(w, "Stage odds")

        # placements
        w = QWidget()
        v = QVBoxLayout(w)
        l1 = QLabel("Expected outcome: most likely finishing order")
        l1.setObjectName("colTitle")
        v.addWidget(l1)
        self.exp_tbl = make_table()
        self.exp_tbl.cellDoubleClicked.connect(lambda r, c: self._open_team(self.exp_tbl, r, col=1))
        v.addWidget(self.exp_tbl, 1)
        l2 = QLabel("Chance of every finishing place")
        l2.setObjectName("colTitle")
        v.addWidget(l2)
        self.place_tbl = make_table()
        self.place_tbl.cellDoubleClicked.connect(lambda r, c: self._open_team(self.place_tbl, r))
        v.addWidget(self.place_tbl, 1)
        self.addTab(w, "Placements")

        # team
        w = QWidget()
        v = QVBoxLayout(w)
        top = QHBoxLayout()
        top.addWidget(QLabel("Team"))
        self.team_box = QComboBox()
        self.team_box.currentTextChanged.connect(self._show_team)
        top.addWidget(self.team_box, 1)
        v.addLayout(top)
        self.summary = QGridLayout()
        self.sum_labels = {}
        for i, k in enumerate(["Win event", "Expected place", "Most likely finish", "Rating", "Playoff dropoff"]):
            t = QLabel(k)
            t.setObjectName("muted")
            val = QLabel("-")
            val.setObjectName("h1")
            self.summary.addWidget(t, 0, i)
            self.summary.addWidget(val, 1, i)
            self.sum_labels[k] = val
        v.addLayout(self.summary)
        self.team_tbl = make_table()
        v.addWidget(self.team_tbl, 2)
        pl = QLabel("Auto parameters (from VRS / HLTV data)")
        pl.setObjectName("colTitle")
        v.addWidget(pl)
        self.param_tbl = make_table()
        v.addWidget(self.param_tbl, 1)
        self.addTab(w, "Team")

        self.empty = QLabel("Run the Monte Carlo to see odds here.")
        self.empty.setObjectName("placeholder")

    # ---------------------------------------------------------------
    def set_result(self, res, session):
        self.res, self.session = res, session
        cur = self.stage_box.currentText()
        self.stage_box.blockSignals(True)
        self.stage_box.clear()
        self.stage_box.addItems(list(res.tables))
        if cur in res.tables:
            self.stage_box.setCurrentText(cur)
        self.stage_box.blockSignals(False)
        self._show_stage(self.stage_box.currentText())

        eo = expected_outcome(res.placement)
        eo["Place"] = eo["Place"].map(place_name)
        fill_table(self.exp_tbl, eo, ["Chance of exactly this place"])
        ov = res.overview.rename(columns={c: place_name(c) for c in res.overview.columns if c[0].isdigit()})
        ov["Most likely finish"] = ov["Most likely finish"].map(place_name)
        fill_table(self.place_tbl, ov)

        cur_t = self.team_box.currentText()
        self.team_box.blockSignals(True)
        self.team_box.clear()
        self.team_box.addItems(sorted(res.overview["Team"]))
        if cur_t:
            self.team_box.setCurrentText(cur_t)
        self.team_box.blockSignals(False)
        self._show_team(self.team_box.currentText())

    def show_stage(self, stage: str):
        if self.res and stage in self.res.tables:
            self.stage_box.setCurrentText(stage)

    def _show_stage(self, stage):
        if not self.res or stage not in self.res.tables:
            return
        df = self.res.tables[stage]
        fill_table(self.stage_tbl, df)
        if "3-0" in df and "0-3" in df:
            et = expected_swiss_table(df)
            if "Most likely record" in et:
                fill_table(self.swiss_tbl, et.drop(columns=["Expected W", "Expected L"]),
                           [c for c in ("Chance of that record", "Chance to play") if c in et])
                self.swiss_tbl.show()
                self.swiss_lbl.show()
                return
        self.swiss_tbl.hide()
        self.swiss_lbl.hide()

    def select_team(self, name: str):
        if self.res is None:
            return
        self.team_box.setCurrentText(name)
        self.setCurrentIndex(2)

    def _open_team(self, tbl, row, col=0):
        it = tbl.item(row, col)
        if it:
            self.select_team(it.text())

    def _show_team(self, team):
        if not self.res or not team:
            return
        ov = self.res.overview
        if team not in set(ov["Team"]):
            return
        row = ov[ov["Team"] == team].iloc[0]
        labs = [c for c in ov.columns if c[0].isdigit()]
        self.sum_labels["Win event"].setText(f"{row[labs[0]]:.1%}" if labs else "-")
        self.sum_labels["Expected place"].setText(f"{row['Expected place']:.1f}")
        self.sum_labels["Most likely finish"].setText(place_name(row["Most likely finish"]))
        bd = self.session.breakdown.get(team, {}) if self.session else {}
        self.sum_labels["Rating"].setText(f"{bd.get('Rating', 0):.0f}")
        self.sum_labels["Playoff dropoff"].setText(f"{bd.get('Playoff dropoff', 0):+.0f}")

        rows = []
        for lab in labs:
            rows.append({"Stage": "Final placement", "Outcome": place_name(lab), "Probability": float(row[lab])})
        for stage, df in self.res.tables.items():
            if df.empty or team not in set(df["Team"]):
                continue
            r = df[df["Team"] == team].iloc[0]
            for lab in self.res.stage_labels[stage]:
                rows.append({"Stage": stage, "Outcome": lab, "Probability": float(r[lab])})
        fill_table(self.team_tbl, pd.DataFrame(rows), ["Probability"])
        self.team_tbl.setSortingEnabled(False)

        if bd:
            items = [(k, v) for k, v in bd.items() if k != "Team"]
            fill_table(self.param_tbl, pd.DataFrame({"Parameter": [k for k, _ in items],
                                                     "Value": [str(v) for _, v in items]}), [])


# =============================================================================
# Accuracy tab (past events)
# =============================================================================
class AccuracyTab(QWidget):
    def __init__(self):
        super().__init__()
        v = QVBoxLayout(self)
        self.head = QLabel("")
        self.head.setObjectName("colTitle")
        self.head.setWordWrap(True)
        v.addWidget(self.head)
        grid = QGridLayout()
        self.cards = {}
        for i, (k, label) in enumerate([("quality", "Quality score"), ("match", "Match score"),
                                        ("vrs", "VRS-only"), ("acc", "Favorite won"),
                                        ("place", "Placement score"), ("champ", "Champion odds")]):
            t = QLabel(label); t.setObjectName("muted")
            val = QLabel("-"); val.setObjectName("h1")
            grid.addWidget(t, 0, i); grid.addWidget(val, 1, i)
            self.cards[k] = val
        v.addLayout(grid)
        self.note = QLabel("")
        self.note.setObjectName("muted")
        self.note.setWordWrap(True)
        v.addWidget(self.note)
        l1 = QLabel("Final placements: predicted vs real"); l1.setObjectName("colTitle")
        v.addWidget(l1)
        self.place_tbl = make_table()
        v.addWidget(self.place_tbl, 1)
        l2 = QLabel("Every match: chance the model gave the real winner"); l2.setObjectName("colTitle")
        v.addWidget(l2)
        self.match_tbl = make_table()
        v.addWidget(self.match_tbl, 1)

    def set_eval(self, ev):
        f = lambda x, s="{:.1f}": "-" if x is None else s.format(x)  # noqa: E731
        self.head.setText(f"{ev.name}  ·  format: {ev.fmt}")
        self.cards["quality"].setText(f(ev.quality))
        self.cards["match"].setText(f(ev.model.get("match_score")))
        self.cards["vrs"].setText(f(ev.vrs_only.get("match_score")))
        acc = ev.model.get("accuracy")
        self.cards["acc"].setText(f(None if acc is None else 100 * acc, "{:.0f}%"))
        self.cards["place"].setText(f(ev.place.get("placement_score")))
        cp = ev.place.get("champion_prob")
        self.cards["champ"].setText(
            "-" if cp is None else f"{100 * cp:.1f}% (#{ev.place.get('champion_pred_rank')})")
        bits = [f"{ev.model.get('matches', 0)} matches",
                f"Brier {f(ev.model.get('brier'), '{:.3f}')} (coin flip 0.250, VRS-only {f(ev.vrs_only.get('brier'), '{:.3f}')})",
                f"log-loss {f(ev.model.get('logloss'), '{:.3f}')}"]
        if ev.place:
            bits.append(f"placement error {ev.place.get('mae_places', 0):.1f} places on average")
        self.note.setText("  ·  ".join(bits) + ("\n" + "\n".join(ev.notes) if ev.notes else "")
                          + "\nMatch score: 0 = coin flip, 100 = perfect. Placement score = 100 × rank correlation.")
        if not ev.placements.empty:
            fill_table(self.place_tbl, ev.placements.drop(columns=["Actual (mid)"]),
                       ["Model chance of actual place", "Model chance to win"])
        else:
            self.place_tbl.setRowCount(0)
        if not ev.matches.empty:
            fill_table(self.match_tbl, ev.matches, ["Model p(winner)", "VRS-only p(winner)"])
        else:
            self.match_tbl.setRowCount(0)


def _set_eval(self, ev):
    if not hasattr(self, "acc_tab"):
        self.acc_tab = AccuracyTab()
    if self.indexOf(self.acc_tab) < 0:
        self.addTab(self.acc_tab, "Accuracy")
    self.acc_tab.set_eval(ev)


def _clear_eval(self):
    if hasattr(self, "acc_tab") and self.indexOf(self.acc_tab) >= 0:
        self.removeTab(self.indexOf(self.acc_tab))


ResultsPanel.set_eval = _set_eval
ResultsPanel.clear_eval = _clear_eval
