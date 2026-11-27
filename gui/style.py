"""Dark theme loosely inspired by HLTV's colors."""

BG = "#1e2430"
PANEL = "#262e3d"
CARD = "#2d3647"
CARD_HOVER = "#36415a"
BORDER = "#3b465c"
TEXT = "#e6e9ef"
MUTED = "#8a94a7"
ACCENT = "#5b8def"
WIN = "#2f7d4f"
WIN_TEXT = "#d9f5e3"
LOSE_TEXT = "#6b7385"
PENDING = "#d9a441"

QSS = f"""
* {{ font-size: 13px; color: {TEXT}; }}
QMainWindow, QDialog, QWidget#root {{ background: {BG}; }}
QToolTip {{ background: {PANEL}; color: {TEXT}; border: 1px solid {BORDER}; }}
QStatusBar {{ background: {PANEL}; color: {MUTED}; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#h1 {{ font-size: 18px; font-weight: 600; }}
QLabel#colTitle {{ font-weight: 600; color: {MUTED}; padding: 2px 4px; }}
QLabel#poolTitle {{ color: {MUTED}; font-size: 12px; padding: 4px 2px 0 2px; }}
QLabel#placeholder {{ color: {MUTED}; font-style: italic; padding: 12px; }}

QPushButton {{
  background: {CARD}; border: 1px solid {BORDER}; border-radius: 6px; padding: 6px 12px;
}}
QPushButton:hover {{ background: {CARD_HOVER}; }}
QPushButton:disabled {{ color: {MUTED}; }}
QPushButton#primary {{ background: {ACCENT}; border: none; font-weight: 600; color: white; }}
QPushButton#primary:hover {{ background: #6f9cf2; }}

QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {{
  background: {CARD}; border: 1px solid {BORDER}; border-radius: 5px; padding: 4px 6px;
}}
QComboBox QAbstractItemView {{ background: {PANEL}; selection-background-color: {ACCENT}; }}

QTabWidget::pane {{ border: 1px solid {BORDER}; background: {BG}; border-radius: 4px; }}
QTabBar::tab {{ background: {PANEL}; padding: 7px 14px; border: 1px solid {BORDER}; border-bottom: none;
               border-top-left-radius: 5px; border-top-right-radius: 5px; margin-right: 2px; color: {MUTED}; }}
QTabBar::tab:selected {{ background: {CARD}; color: {TEXT}; }}

QTableWidget, QListWidget {{
  background: {PANEL}; alternate-background-color: #2a3242; gridline-color: {BORDER};
  border: 1px solid {BORDER}; border-radius: 4px;
}}
QHeaderView::section {{ background: {CARD}; color: {MUTED}; border: none; padding: 5px; font-weight: 600; }}
QTableWidget::item:selected, QListWidget::item:selected {{ background: {ACCENT}; }}

QScrollArea {{ border: none; background: {BG}; }}
QProgressBar {{ background: {CARD}; border: 1px solid {BORDER}; border-radius: 5px; text-align: center; height: 18px; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 5px; }}
QCheckBox::indicator {{ width: 15px; height: 15px; }}
QGroupBox {{ border: 1px solid {BORDER}; border-radius: 6px; margin-top: 14px; padding-top: 8px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 8px; color: {MUTED}; }}

QFrame#card {{ background: {CARD}; border: 1px solid {BORDER}; border-radius: 6px; }}
QFrame#card[pending="true"] {{ border: 1px solid {PENDING}; }}
QFrame#teamRow {{ border-radius: 4px; }}
QFrame#teamRow:hover {{ background: {CARD_HOVER}; }}
QFrame#teamRow[state="win"] {{ background: {WIN}; }}
QFrame#teamRow[state="win"] QLabel {{ color: {WIN_TEXT}; font-weight: 600; }}
QFrame#teamRow[state="lose"] QLabel {{ color: {LOSE_TEXT}; }}
QFrame#teamRow[locked="true"] {{ border: 1px dashed {MUTED}; }}
QLabel#rank {{ color: {MUTED}; font-size: 11px; }}
QLabel#prob {{ color: {MUTED}; font-size: 12px; }}
QLabel#bo {{ color: {MUTED}; font-size: 11px; }}
QFrame#resultBox {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 6px; }}
QFrame#pool {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 8px; }}
QFrame#pool[kind="adv"] {{ background: #213b2c; border: 1px solid #3f8a5c; }}
QFrame#pool[kind="out"] {{ background: #3a2426; border: 1px solid #8a4a4f; }}
QLabel#poolHead {{ color: {MUTED}; font-weight: 600; font-size: 12px; letter-spacing: 0.5px; }}
QLabel#finalTeam {{ padding: 3px 4px; font-weight: 600; }}
QLabel#finalTbd {{ padding: 3px 4px; color: {MUTED}; font-style: italic; }}
QFrame#card[tbd="true"] {{ background: transparent; border: 1px dashed {BORDER}; }}
QFrame#teamRow[state="tbd"] QLabel {{ color: {MUTED}; font-style: italic; }}
"""


def apply_palette(app):
    """Dark palette so built-in Qt widgets (calendars, menus, popups) match the theme."""
    from PySide6.QtGui import QPalette, QColor
    p = QPalette()
    c = QColor
    for role, col in (
        (QPalette.Window, BG), (QPalette.WindowText, TEXT), (QPalette.Base, PANEL),
        (QPalette.AlternateBase, "#2a3242"), (QPalette.Text, TEXT), (QPalette.Button, CARD),
        (QPalette.ButtonText, TEXT), (QPalette.Highlight, ACCENT), (QPalette.HighlightedText, "#ffffff"),
        (QPalette.ToolTipBase, PANEL), (QPalette.ToolTipText, TEXT), (QPalette.PlaceholderText, MUTED),
        (QPalette.Link, ACCENT), (QPalette.BrightText, "#ffffff"),
    ):
        p.setColor(role, c(col))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, c("#5d6678"))
    app.setPalette(p)


def style_date_edit(de):
    """Readable calendar popup: no red weekends, clear day numbers."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QTextCharFormat, QColor, QBrush
    cal = de.calendarWidget()
    fmt = QTextCharFormat()
    fmt.setForeground(QBrush(QColor(TEXT)))
    for day in (Qt.Saturday, Qt.Sunday):
        cal.setWeekdayTextFormat(day, fmt)
    head = QTextCharFormat()
    head.setForeground(QBrush(QColor(MUTED)))
    head.setBackground(QBrush(QColor(CARD)))
    cal.setHeaderTextFormat(head)
    cal.setGridVisible(False)
    cal.setVerticalHeaderFormat(cal.VerticalHeaderFormat.NoVerticalHeader)
    de.setDisplayFormat("yyyy-MM-dd")


QSS += f"""
QDateEdit, QAbstractSpinBox {{
  background: {CARD}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 5px; padding: 4px 6px;
}}
QDateEdit::drop-down {{ border: none; width: 18px; }}
QCalendarWidget QWidget {{ background: {PANEL}; color: {TEXT}; }}
QCalendarWidget QWidget#qt_calendar_navigationbar {{ background: {CARD}; }}
QCalendarWidget QToolButton {{
  background: transparent; color: {TEXT}; font-weight: 600; border: none; padding: 4px 8px; margin: 2px;
}}
QCalendarWidget QToolButton:hover {{ background: {CARD_HOVER}; border-radius: 4px; }}
QCalendarWidget QToolButton::menu-indicator {{ image: none; }}
QCalendarWidget QMenu {{ background: {PANEL}; color: {TEXT}; }}
QCalendarWidget QSpinBox {{ background: {CARD}; color: {TEXT}; }}
QCalendarWidget QAbstractItemView:enabled {{
  background: {PANEL}; color: {TEXT}; selection-background-color: {ACCENT}; selection-color: white; outline: 0;
}}
QCalendarWidget QAbstractItemView:disabled {{ color: #5d6678; }}
QMenu {{ background: {PANEL}; border: 1px solid {BORDER}; }}
QMenu::item:selected {{ background: {ACCENT}; }}
QLineEdit#search {{ padding: 6px 10px; border-radius: 14px; }}
"""
