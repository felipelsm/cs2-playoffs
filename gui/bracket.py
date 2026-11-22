"""
HLTV-style clickable brackets.

Swiss: HLTV pick'em layout. Each column is a round; each record pool (1-0,
0-1, ...) is a box. Green arrows show where winners go, red arrows where
losers go. Finished records (3-0, 0-3, ...) get their own boxes in the column
where they are decided. Future pools show placeholders so the whole map is
visible from the start.

Elimination: classic bracket with connector lines; future matches show TBD
(or the team that already advanced).

Click a team to make it win, click again to clear.
"""
from __future__ import annotations

import math
from math import comb

from PySide6.QtCore import Qt, Signal, QPointF, QRectF
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QBrush, QPolygonF
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget, QSizePolicy,
)

CARD_W = 236
WIN_COL = QColor(91, 196, 128, 200)
LOSE_COL = QColor(224, 112, 112, 180)
LINE_COL = QColor(110, 124, 150, 220)

ROUND_TITLES_ELIM = {1: "Grand final", 2: "Semifinals", 4: "Quarterfinals", 8: "Round of 16", 16: "Round of 32"}
GSL_TITLES = {1: "Opening matches", 2: "Winners & elimination", 3: "Decider"}


# =============================================================================
# Cards
# =============================================================================
class TeamRow(QFrame):
    clicked = Signal()

    def __init__(self, rank, name: str, prob: float | None, state: str, locked: bool):
        super().__init__()
        self.setObjectName("teamRow")
        self.setProperty("state", state)
        self.setProperty("locked", "true" if locked else "false")
        clickable = not locked and prob is not None
        self.setCursor(Qt.PointingHandCursor if clickable else Qt.ArrowCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 3, 6, 3)
        lay.setSpacing(6)
        r = QLabel(f"#{rank}" if rank else "")
        r.setObjectName("rank")
        r.setFixedWidth(30)
        n = QLabel(name)
        n.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        p = QLabel(f"{prob:.0%}" if prob is not None else "")
        p.setObjectName("prob")
        p.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        for w in (r, n, p):
            lay.addWidget(w)
        self.clickable = clickable
        if locked:
            self.setToolTip("Locked by a matchup rule")
        elif clickable:
            self.setToolTip("Click to pick this team. Click again to clear.")

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton and self.clickable:
            self.clicked.emit()


class MatchCard(QFrame):
    picked = Signal(object, object)

    def __init__(self, m: dict | None, show_bo: bool = True, tbd: tuple = ("TBD", "TBD")):
        super().__init__()
        self.setObjectName("card")
        self.setFixedWidth(CARD_W)
        self.m = m
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 3 if show_bo else 4, 4, 4)
        lay.setSpacing(2)
        if m is None:
            self.setProperty("tbd", "true")
            if show_bo:
                lay.addWidget(self._bo_label(""))
            for name in tbd:
                lay.addWidget(TeamRow("", name, None, "tbd", False))
            return
        pending = m["winner"] is None
        self.setProperty("pending", "true" if pending else "false")
        if show_bo:
            lay.addWidget(self._bo_label(f"Bo{m['bo']}" + ("  ·  rule" if m["by_rule"] else "")))
        for name, rank, prob in ((m["a"], m["rank_a"], m["p"]), (m["b"], m["rank_b"], 1 - m["p"])):
            state = "open" if pending else ("win" if m["winner"] == name else "lose")
            row = TeamRow(rank, name, prob, state, m["by_rule"])
            row.clicked.connect(lambda n=name: self._click(n))
            lay.addWidget(row)

    @staticmethod
    def _bo_label(txt):
        bo = QLabel(txt)
        bo.setObjectName("bo")
        return bo

    def _click(self, name):
        self.picked.emit(self.m["key"], None if self.m["winner"] == name else name)


# =============================================================================
# Canvas base: draws connectors underneath child widgets
# =============================================================================
class Canvas(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("root")
        self.links: list[tuple[QWidget, QWidget, QColor, bool]] = []   # (src, dst, color, arrow)
        self.elbow = False

    def paintEvent(self, e):  # noqa: N802
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        for src, dst, color, arrow in self.links:
            if not src.isVisible() or not dst.isVisible():
                continue
            a = self._anchor(src, right=True)
            b = self._anchor(dst, right=False)
            pen = QPen(color, 2.2 if arrow else 1.6)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            path = QPainterPath(a)
            if self.elbow:
                mx = (a.x() + b.x()) / 2
                path.lineTo(mx, a.y())
                path.lineTo(mx, b.y())
                path.lineTo(b)
            else:
                dx = max(30.0, (b.x() - a.x()) * 0.5)
                path.cubicTo(QPointF(a.x() + dx, a.y()), QPointF(b.x() - dx, b.y()), b)
            p.drawPath(path)
            if arrow:
                p.setBrush(QBrush(color))
                p.setPen(Qt.NoPen)
                tip = b
                p.drawPolygon(QPolygonF([tip, QPointF(tip.x() - 9, tip.y() - 5), QPointF(tip.x() - 9, tip.y() + 5)]))
        p.end()

    def _anchor(self, w: QWidget, right: bool) -> QPointF:
        r = QRectF(w.mapTo(self, w.rect().topLeft()), w.size())
        y = r.top() + min(r.height() / 2, 60) if getattr(w, "anchor_top", False) else r.center().y()
        return QPointF(r.right() + (2 if right else 0), y) if right else QPointF(r.left() - 2, y)


# =============================================================================
# Swiss
# =============================================================================
class PoolBox(QFrame):
    def __init__(self, title: str, kind: str = "pool"):
        super().__init__()
        self.setObjectName("pool")
        self.setProperty("kind", kind)       # pool | adv | out
        self.anchor_top = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 8)
        lay.setSpacing(5)
        t = QLabel(title)
        t.setObjectName("poolHead")
        lay.addWidget(t)
        self.lay = lay


def _swiss_pool_sizes(n: int, wins: int) -> dict:
    """Expected number of teams in each (w, l) pool for a symmetric Swiss."""
    sizes = {}
    for r in range(1, 2 * wins):
        k = r - 1
        for w in range(0, k + 1):
            l = k - w
            if w < wins and l < wins:
                sizes[(w, l)] = round(n * comb(k, w) / 2 ** k)
    return sizes


def _final_sizes(n: int, wins: int) -> dict:
    out = {}
    for l in range(wins):           # wins-l
        out[(wins, l)] = round(n * comb(wins - 1 + l, l) / 2 ** (wins + l))
    for w in range(wins):
        out[(w, wins)] = round(n * comb(wins - 1 + w, w) / 2 ** (wins + w))
    return out


def build_swiss(canvas: Canvas, matches: list[dict], records: dict, wins: int, n: int,
                bo_mode: str, picked_cb) -> None:
    row = QHBoxLayout(canvas)
    row.setContentsMargins(14, 12, 14, 14)
    row.setSpacing(56)
    rounds = 2 * wins - 1
    sizes = _swiss_pool_sizes(n, wins)
    fsizes = _final_sizes(n, wins)
    pools: dict[tuple, PoolBox] = {}
    finals: dict[tuple, PoolBox] = {}

    def bo_for(w, l):
        if bo_mode == "bo1":
            return 1
        if bo_mode == "bo3":
            return 3
        return 3 if (w == wins - 1 or l == wins - 1) else 1

    for rnd in range(1, rounds + 2):           # +1 column for the last results
        col = QVBoxLayout()
        col.setSpacing(16)
        title = QLabel(f"Round {rnd}" if rnd <= rounds else "Final standings")
        title.setObjectName("colTitle")
        col.addWidget(title)
        col.addStretch(1)
        items = []
        # results decided after the previous round (k = rnd-1 matches played)
        k = rnd - 1
        for (w, l), size in fsizes.items():
            if w + l == k:
                items.append(((w - l), "final", (w, l)))
        if rnd <= rounds:
            for (w, l) in sizes:
                if w + l == rnd - 1:
                    items.append(((w - l), "pool", (w, l)))
        items.sort(key=lambda x: -x[0])
        for _, kind, (w, l) in items:
            if kind == "pool":
                box = PoolBox(f"{w}-{l}   ·   Bo{bo_for(w, l)}")
                ms = [m for m in matches if m["round"] == rnd and m["pool"] == f"{w}-{l}"]
                if ms:
                    for m in ms:
                        c = MatchCard(m, show_bo=False)
                        c.picked.connect(picked_cb)
                        box.lay.addWidget(c)
                else:
                    for _ in range(max(1, sizes[(w, l)] // 2)):
                        box.lay.addWidget(MatchCard(None, show_bo=False))
                pools[(w, l)] = box
            else:
                adv = w == wins
                box = PoolBox(f"{w}-{l}   ·   {'Advanced' if adv else 'Eliminated'}", "adv" if adv else "out")
                teams = [t for t, r in records.items() if r == (w, l)]
                for t in teams:
                    lab = QLabel(t)
                    lab.setObjectName("finalTeam")
                    box.lay.addWidget(lab)
                for _ in range(max(0, fsizes[(w, l)] - len(teams))):
                    lab = QLabel("TBD")
                    lab.setObjectName("finalTbd")
                    box.lay.addWidget(lab)
                box.setFixedWidth(CARD_W)
                finals[(w, l)] = box
            col.addWidget(box)
        col.addStretch(1)
        holder = QWidget()
        holder.setLayout(col)
        row.addWidget(holder)
    row.addStretch(1)

    # arrows
    for (w, l), box in pools.items():
        for (tw, tl), color in (((w + 1, l), WIN_COL), ((w, l + 1), LOSE_COL)):
            dst = pools.get((tw, tl)) or finals.get((tw, tl))
            if dst is not None:
                canvas.links.append((box, dst, color, True))


# =============================================================================
# Single elimination
# =============================================================================
def build_elim(canvas: Canvas, matches: list[dict], n_teams: int, picked_cb, final_bo: int | None = None):
    canvas.elbow = True
    rounds = max(1, int(math.log2(max(2, n_teams))))
    by_round: dict[int, list] = {}
    for m in matches:
        by_round.setdefault(m["round"], []).append(m)

    card_h = 92
    gap = 18
    col_w = CARD_W + 70
    top = 44
    cards: dict[tuple, MatchCard] = {}
    ys: dict[tuple, float] = {}
    for r in range(1, rounds + 1):
        n_m = n_teams // (2 ** r)
        left = n_m
        title = QLabel(ROUND_TITLES_ELIM.get(left, f"Round {r}"), canvas)
        title.setObjectName("colTitle")
        title.move(14 + (r - 1) * col_w, 10)
        rms = by_round.get(r, [])
        for i in range(n_m):
            if r == 1:
                y = top + i * (card_h + gap)
            else:
                y = (ys[(r - 1, 2 * i)] + ys[(r - 1, 2 * i + 1)]) / 2
            ys[(r, i)] = y
            if i < len(rms):
                c = MatchCard(rms[i])
                c.picked.connect(picked_cb)
            else:
                # show teams that already advanced into this slot
                names = []
                for f in (2 * i, 2 * i + 1):
                    prev = by_round.get(r - 1, [])
                    names.append(prev[f]["winner"] if f < len(prev) and prev[f]["winner"] else "TBD")
                c = MatchCard(None, tbd=tuple(names))
            c.setParent(canvas)
            c.adjustSize()
            c.move(14 + (r - 1) * col_w, int(y))
            cards[(r, i)] = c
            if r > 1:
                for f in (2 * i, 2 * i + 1):
                    canvas.links.append((cards[(r - 1, f)], c, LINE_COL, False))
    h = top + (n_teams // 2) * (card_h + gap) + 20
    canvas.setMinimumSize(14 + rounds * col_w, h)


# =============================================================================
# Generic column view (GSL, round robin)
# =============================================================================
def build_columns(canvas: Canvas, matches, kind, total_rounds, group_of, picked_cb):
    row = QHBoxLayout(canvas)
    row.setContentsMargins(14, 12, 14, 14)
    row.setSpacing(40)
    rounds = sorted({m["round"] for m in matches})
    per_col = 6 if kind == "rr" else 10**6
    cols = []
    if kind == "rr":
        ms = sorted(matches, key=lambda m: m["round"])
        for i in range(0, max(1, len(ms)), per_col):
            cols.append(("All matches" if i == 0 else "", ms[i:i + per_col]))
    else:
        for r in range(1, max(total_rounds, max(rounds, default=0)) + 1):
            cols.append((GSL_TITLES.get(r, f"Round {r}"), [m for m in matches if m["round"] == r]))
    for title, ms in cols:
        col = QVBoxLayout()
        col.setSpacing(10)
        t = QLabel(title)
        t.setObjectName("colTitle")
        col.addWidget(t)
        if not ms:
            ph = QLabel("Pick every match of the previous round to see these pairings")
            ph.setObjectName("placeholder")
            ph.setWordWrap(True)
            ph.setFixedWidth(CARD_W)
            col.addWidget(ph)
        groups: dict[str, list] = {}
        for m in ms:
            g = f"Group {group_of.get(m['a'], '?')}" if (kind == "gsl" and group_of) else ""
            groups.setdefault(g, []).append(m)
        for g, gm in groups.items():
            box = PoolBox(g) if g else None
            for m in gm:
                c = MatchCard(m)
                c.picked.connect(picked_cb)
                (box.lay if box else col).addWidget(c)
            if box:
                col.addWidget(box)
        col.addStretch(1)
        holder = QWidget()
        holder.setLayout(col)
        row.addWidget(holder)
    row.addStretch(1)


# =============================================================================
class StageView(QScrollArea):
    picked = Signal(object, object)

    def __init__(self, stage: str):
        super().__init__()
        self.stage = stage
        self.setWidgetResizable(True)

    def render(self, stage_matches, kind, total_rounds, records=None, wins_needed=3, group_of=None,
               n_teams=16, bo_mode="valve"):
        canvas = Canvas()
        if kind == "swiss":
            build_swiss(canvas, stage_matches, records or {}, wins_needed, n_teams, bo_mode, self.picked.emit)
        elif kind == "elim":
            build_elim(canvas, stage_matches, n_teams, self.picked.emit)
        else:
            build_columns(canvas, stage_matches, kind, total_rounds, group_of or {}, self.picked.emit)
        self.setWidget(canvas)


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
