"""CS2 Tournament Simulator. Run:  python main.py"""
import sys

from PySide6.QtWidgets import QApplication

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
