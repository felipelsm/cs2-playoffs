"""Loading overlay: dims a widget and shows a spinning wheel with a message."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, QRectF, QEvent
from PySide6.QtGui import QColor, QPainter, QPen, QFont
from PySide6.QtWidgets import QWidget


class BusyOverlay(QWidget):
    def __init__(self, target: QWidget):
        # Sit on top of `target` as a sibling (a QSplitter would swallow a child as a new pane)
        super().__init__(target.parentWidget())
        self.target = target
        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self._angle = 0
        self._msg = ""
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        target.installEventFilter(self)
        self.hide()

    def start(self, msg: str = "Working…"):
        self._msg = msg
        self.setGeometry(self.target.geometry())
        self.raise_()
        self.show()
        self._timer.start()

    def set_message(self, msg: str):
        self._msg = msg
        self.update()

    def stop(self):
        self._timer.stop()
        self.hide()

    def eventFilter(self, obj, e):  # noqa: N802
        if obj is self.target and e.type() in (QEvent.Resize, QEvent.Move) and self.isVisible():
            self.setGeometry(obj.geometry())
        return False

    def _tick(self):
        self._angle = (self._angle + 6) % 360
        self.update()

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(20, 24, 32, 170))
        r = 26
        c = self.rect().center()
        box = QRectF(c.x() - r, c.y() - r - 20, 2 * r, 2 * r)
        p.setPen(QPen(QColor(70, 82, 104), 6, Qt.SolidLine, Qt.RoundCap))
        p.drawEllipse(box)
        p.setPen(QPen(QColor(91, 141, 239), 6, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(box, -self._angle * 16, 100 * 16)
        p.setPen(QColor(230, 233, 239))
        f = QFont(p.font())
        f.setPointSize(11)
        p.setFont(f)
        p.drawText(QRectF(0, box.bottom() + 14, self.width(), 60), Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap,
                   self._msg)
        p.end()
