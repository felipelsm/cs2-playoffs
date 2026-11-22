"""
HLTV-style clickable bracket.

StageView shows one stage as columns of rounds. Swiss rounds are split into
record pools (1-0, 0-1, ...). Click a team to make it the winner, click it
again to clear the pick. Rounds that can't be paired yet show a placeholder.
"""
from __future__ import annotations

import math

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget, QSizePolicy,
)

ROUND_TITLES_ELIM = {1: "Grand final", 2: "Semifinals", 4: "Quarterfinals", 8: "Round of 16", 16: "Round of 32"}
GSL_TITLES = {1: "Opening matches", 2: "Winners & elimination", 3: "Decider"}


def _repolish(w):
    w.style().unpolish(w)
    w.style().polish(w)
    for c in w.findChildren(QLabel):
        c.style().unpolish(c)
        c.style().polish(c)


class TeamRow(QFrame):
    clicked = Signal()

    def __init__(self, rank: int, name: str, prob: float, state: str, locked: bool):
        super().__init__()
        self.setObjectName("teamRow")
        self.setProperty("state", state)
        self.setProperty("locked", "true" if locked else "false")
        self.setCursor(Qt.ArrowCursor if locked else Qt.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 3, 6, 3)
        lay.setSpacing(6)
        r = QLabel(f"#{rank}")
        r.setObjectName("rank")
        r.setFixedWidth(30)
        n = QLabel(name)
        n.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        p = QLabel(f"{prob:.0%}")
        p.setObjectName("prob")
        p.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        for wdg in (r, n, p):
            lay.addWidget(wdg)
        self.locked = locked
        self.setToolTip("Locked by a matchup rule" if locked else "Click to pick this team. Click again to clear.")

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton and not self.locked:
            self.clicked.emit()


class MatchCard(QFrame):
    picked = Signal(object, object)       # (key, winner name or None)

    def __init__(self, m: dict):
        super().__init__()
        self.setObjectName("card")
        self.m = m
        pending = m["winner"] is None
        self.setProperty("pending", "true" if pending else "false")
        self.setMinimumWidth(220)
        self.setMaximumWidth(300)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 3, 4, 4)
        lay.setSpacing(2)
        bo = QLabel(f"Bo{m['bo']}" + ("  ·  rule" if m["by_rule"] else ""))
        bo.setObjectName("bo")
        lay.addWidget(bo)
        for name, rank, prob in ((m["a"], m["rank_a"], m["p"]), (m["b"], m["rank_b"], 1 - m["p"])):
            state = "open" if pending else ("win" if m["winner"] == name else "lose")
            row = TeamRow(rank, name, prob, state, m["by_rule"])
            row.clicked.connect(lambda n=name: self._click(n))
            lay.addWidget(row)

    def _click(self, name):
        new = None if self.m["winner"] == name else name
        self.picked.emit(self.m["key"], new)


class StageView(QScrollArea):
    picked = Signal(object, object)

    def __init__(self, stage: str):
        super().__init__()
        self.stage = stage
        self.setWidgetResizable(True)
        self._root = None

    def render(self, stage_matches: list[dict], kind: str, total_rounds: int,
               records: dict | None = None, wins_needed: int = 3, group_of: dict | None = None):
        root = QWidget()
        root.setObjectName("root")
        row = QHBoxLayout(root)
        row.setContentsMargins(10, 10, 10, 10)
        row.setSpacing(14)
        rounds = sorted({m["round"] for m in stage_matches})
        n_first = sum(1 for m in stage_matches if m["round"] == 1)

        for rnd in range(1, max(total_rounds, max(rounds, default=0)) + 1):
            col = QVBoxLayout()
            col.setSpacing(6)
            title = QLabel(self._round_title(kind, rnd, n_first))
            title.setObjectName("colTitle")
            col.addWidget(title)
            ms = [m for m in stage_matches if m["round"] == rnd]
            if not ms:
                ph = QLabel("Pick every match of the previous round to see these pairings"
                            if rnd > 1 else "Waiting for the previous stage")
                ph.setObjectName("placeholder")
                ph.setWordWrap(True)
                ph.setFixedWidth(220)
                col.addWidget(ph)
                col.addStretch(1)
            elif kind == "elim":
                col.addStretch(1)
                for m in ms:
                    col.addWidget(self._card(m))
                    col.addStretch(1)
            else:
                pools: dict[str, list] = {}
                for m in ms:
                    if kind == "swiss":
                        label = f"{m['pool']}"
                    elif kind == "gsl":
                        label = f"Group {group_of.get(m['a'], '?')}" if group_of else ""
                    else:
                        label = ""
                    pools.setdefault(label, []).append(m)
                for label, pm in pools.items():
                    if label:
                        pl = QLabel(label + (f"  ·  Bo{pm[0]['bo']}" if kind == "swiss" else ""))
                        pl.setObjectName("poolTitle")
                        col.addWidget(pl)
                    for m in pm:
                        col.addWidget(self._card(m))
                col.addStretch(1)
            w = QWidget()
            w.setLayout(col)
            row.addWidget(w)

        if kind == "swiss" and records:
            row.addWidget(self._swiss_results(records, wins_needed))
        row.addStretch(1)
        self.setWidget(root)
        self._root = root

    def _card(self, m):
        c = MatchCard(m)
        c.picked.connect(self.picked.emit)
        return c

    def _round_title(self, kind, rnd, n_first):
        if kind == "swiss":
            return f"Round {rnd}"
        if kind == "gsl":
            return GSL_TITLES.get(rnd, f"Round {rnd}")
        if kind == "elim" and n_first:
            left = n_first // (2 ** (rnd - 1))
            return ROUND_TITLES_ELIM.get(left, f"Round {rnd}")
        return f"Round {rnd}" if kind != "rr" else "All matches"

    def _swiss_results(self, records: dict, wins_needed: int):
        box = QFrame()
        box.setObjectName("resultBox")
        lay = QVBoxLayout(box)
        t = QLabel("Results")
        t.setObjectName("colTitle")
        lay.addWidget(t)
        adv = sorted([(n, r) for n, r in records.items() if r[0] >= wins_needed], key=lambda x: (x[1][1]))
        out = sorted([(n, r) for n, r in records.items() if r[1] >= wins_needed], key=lambda x: (-x[1][0]))
        for title, items, color in (("Advanced", adv, "#7fd6a0"), ("Eliminated", out, "#e08585")):
            h = QLabel(title)
            h.setObjectName("poolTitle")
            lay.addWidget(h)
            if not items:
                ph = QLabel("-")
                ph.setObjectName("muted")
                lay.addWidget(ph)
            for n, (w, l) in items:
                lab = QLabel(f"<span style='color:{color}'>{w}-{l}</span>&nbsp;&nbsp;{n}")
                lay.addWidget(lab)
        lay.addStretch(1)
        box.setMinimumWidth(190)
        return box


def stage_kind(fmt: str, stage: str) -> str:
    if stage in ("Playoffs", "Bracket"):
        return "elim"
    if stage == "Groups":
        return "gsl"
    if stage == "Round robin":
        return "rr"
    return "swiss"


def total_rounds(kind: str, n_teams: int, wins: int = 3) -> int:
    if kind == "swiss":
        return 2 * wins - 1
    if kind == "gsl":
        return 3
    if kind == "elim":
        return max(1, int(math.log2(max(2, n_teams))))
    return 1
