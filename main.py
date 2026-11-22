"""CS2 Tournament Simulator. Run:  python main.py"""
import sys

from PySide6.QtCore import Qt, QCoreApplication
from PySide6.QtWidgets import QApplication

try:  # Qt WebEngine (used to load HLTV like a real browser) must be imported before the app exists
    QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    import PySide6.QtWebEngineWidgets  # noqa: F401
except ImportError:
    pass

from gui.main_window import MainWindow
from gui.style import QSS


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("CS2 Tournament Simulator")
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
