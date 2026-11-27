"""CS2 Tournament Simulator. Run:  python main.py"""
import sys

# NOTE: simulations run in worker processes that re-import this file, so everything
# Qt-related is imported inside main() to keep those workers light.


def _excepthook(kind, value, tb):
    """Log unexpected errors instead of letting them close the app."""
    import traceback
    traceback.print_exception(kind, value, tb)
    try:
        from core.applog import log
        log("Unexpected error:\n" + "".join(traceback.format_exception(kind, value, tb)))
    except Exception:  # noqa: BLE001
        pass
    try:
        from PySide6.QtWidgets import QApplication
        win = QApplication.activeWindow()
        if win is not None:
            win.statusBar().showMessage(f"Error: {value}", 10000) if hasattr(win, "statusBar") else None
    except Exception:  # noqa: BLE001
        pass


def main():
    from PySide6.QtCore import Qt, QCoreApplication
    from PySide6.QtWidgets import QApplication

    try:  # Qt WebEngine (loads HLTV like a real browser) must be imported before the app exists
        QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
        import PySide6.QtWebEngineWidgets  # noqa: F401
    except ImportError:
        pass
    from gui.main_window import MainWindow
    from gui.style import QSS, apply_palette

    sys.excepthook = _excepthook
    app = QApplication(sys.argv)
    app.setApplicationName("CS2 Tournament Simulator")
    app.setStyle("Fusion")
    apply_palette(app)
    app.setStyleSheet(QSS)
    w = MainWindow()
    w.show()
    code = app.exec()
    w.shutdown()
    sys.exit(code)


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    main()
