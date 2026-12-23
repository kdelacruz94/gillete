"""Shared dark palette and native Qt controls for both editors."""

from pathlib import Path

from PySide6.QtGui import QColor, QFontInfo, QPalette
from PySide6.QtWidgets import QApplication

BG, SURFACE, SURFACE2, BORDER = '#101419', '#191f27', '#242d38', '#35404d'
TEXT, MUTED, ACCENT, HYPERSHIFT = '#eff4fa', '#afbdcc', '#6de3cc', '#ffc574'
TICK, UP, DOWN = (Path(__file__).with_name('images') / f'{name}.png' for name in ('tick', 'up', 'down'))
FROM_MOUSE, ALT, ERROR = '#a5b4c4', '#a5b4c4', '#ff9898'
FIELD_BORDER = '#6b7e94'  # Where a field starts must stand out 3:1 from every background it sits on.


def color(value, alpha=None):
    result = QColor(value)
    if alpha is not None:
        result.setAlphaF(alpha)
    return result


def palette():
    """Dark colours for every widget in the window, hosted panels and dialogs included."""
    result = QPalette()
    for role, value in ((QPalette.ColorRole.Window, BG), (QPalette.ColorRole.WindowText, TEXT),
                        (QPalette.ColorRole.Base, BG), (QPalette.ColorRole.AlternateBase, SURFACE),
                        (QPalette.ColorRole.Text, TEXT), (QPalette.ColorRole.Button, SURFACE2),
                        (QPalette.ColorRole.ButtonText, TEXT), (QPalette.ColorRole.ToolTipBase, SURFACE),
                        (QPalette.ColorRole.ToolTipText, TEXT), (QPalette.ColorRole.Highlight, '#24534e'),
                        (QPalette.ColorRole.HighlightedText, TEXT), (QPalette.ColorRole.PlaceholderText, MUTED),
                        (QPalette.ColorRole.Link, ACCENT), (QPalette.ColorRole.Mid, BORDER),
                        (QPalette.ColorRole.Light, '#4a4e55'), (QPalette.ColorRole.Midlight, '#3f4247'),
                        (QPalette.ColorRole.Dark, '#141517'), (QPalette.ColorRole.Shadow, '#000000')):
        result.setColor(role, QColor(value))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        result.setColor(QPalette.ColorGroup.Disabled, role, QColor('#8796a6'))
    return result


def scaled(pixels):
    """A size that is this many pixels at the usual 10 pt application font, and grows with a larger one."""
    return round(pixels * max(1, QFontInfo(QApplication.font()).pixelSize() / 13))


def sheet():
    """The style sheet of every window, with text in proportion to the application font."""
    return f"""
QMainWindow, QDialog, QScrollArea, QScrollArea > QWidget > QWidget {{ background: {BG}; color: {TEXT}; }}
QLabel {{ color: {TEXT}; background: transparent; }}
QLabel[muted="true"] {{ color: {MUTED}; }}
QLabel[small="true"] {{ font-size: {scaled(12)}px; }}
QLabel[heading="true"] {{ font-weight: 600; font-size: {scaled(15)}px; }}
QLabel[title="true"] {{ font-weight: 650; font-size: {scaled(20)}px; }}
QLabel[hsline="true"] {{ color: {HYPERSHIFT}; font-size: {scaled(12)}px; }}
QLabel[metric="true"] {{ color: {ACCENT}; font-weight: 650; font-size: {scaled(22)}px; }}
QLabel[warning="true"] {{ color: {HYPERSHIFT}; }}
QLabel[error="true"] {{ color: {ERROR}; }}
QLabel[accent="true"] {{ color: {ACCENT}; }}
QFrame#topbar {{ background: {SURFACE}; border-bottom: 1px solid {BORDER}; }}
QFrame#subtabs {{ border-bottom: 1px solid {BORDER}; }}
QFrame#card, QGroupBox {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 9px; }}
QGroupBox {{ margin-top: 10px; padding-top: 10px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 5px; color: {MUTED}; }}
QFrame#banner {{ background: #342d22; border-left: 3px solid {HYPERSHIFT}; }}
QFrame#banner[info="true"] {{ background: #19302e; border-left: 3px solid {ACCENT}; }}
QFrame#banner[error="true"] {{ background: #39232a; border-left: 3px solid {ERROR}; }}
QFrame#toast {{ background: {SURFACE2}; border: 1px solid #627185; border-radius: 9px; }}
QFrame#toast[error="true"] {{ background: #39232a; border-color: {ERROR}; }}
QFrame#pic {{ border: 2px solid transparent; border-radius: 10px; }}
QFrame#pic[hs="true"] {{ border-color: {HYPERSHIFT}; }}
QPushButton, QToolButton[thumb="true"] {{
    background: {SURFACE2}; border: 1px solid #465468; border-radius: 6px; padding: 6px 11px; color: {TEXT};
}}
QPushButton[small="true"] {{ padding: 4px 9px; font-size: {scaled(12)}px; }}
QPushButton[primary="true"] {{ background: {ACCENT}; border-color: {ACCENT}; color: #0b2422; font-weight: 600; }}
QPushButton[primary="true"]:hover {{ background: #95f2df; }}
QPushButton[link="true"] {{ background: transparent; border: 1px solid transparent; padding: 4px 3px; color: {ACCENT}; }}
QPushButton[link="true"]:hover {{ text-decoration: underline; }}
QPushButton[danger="true"] {{ color: {ERROR}; border-color: #70404b; background: #33232a; }}
QPushButton[tab="true"] {{ background: transparent; border: 1px solid transparent; padding: 6px 10px; color: {MUTED}; }}
QPushButton[tab="true"]:checked, QPushButton[seg="true"]:checked, QToolButton[thumb="true"]:checked {{
    background: #1c3939; color: {ACCENT}; border-color: #42746e;
}}
QPushButton[seg="true"] {{ background: {BG}; border: 1px solid {BORDER}; padding: 5px 12px; color: {MUTED}; }}
QPushButton[seg="true"][hs="true"]:checked {{ color: {HYPERSHIFT}; background: #3a3021; border-color: #977444; }}
QToolButton[thumb="true"] {{ background: transparent; padding: 3px 9px; }}
QPushButton[chip="true"] {{ background: transparent; padding: 3px 8px; font-size: {scaled(12)}px; }}
QPushButton:hover, QToolButton[thumb="true"]:hover, QPushButton[tab="true"]:hover,
QPushButton[seg="true"]:hover {{ border-color: #8598ad; }}
QPushButton:checked {{ background: #20413f; border-color: {ACCENT}; color: {ACCENT}; }}
QPushButton:pressed {{ background: #354653; }}
QPushButton:disabled, QPushButton[primary="true"]:disabled, QPushButton[danger="true"]:disabled {{
    background: #202630; border-color: {BORDER}; color: #8796a6;
}}
QPushButton[link="true"]:disabled {{ background: transparent; color: #8796a6; border-color: transparent; }}
QPushButton:focus, QPushButton[link="true"]:focus, QPushButton[tab="true"]:focus,
QPushButton[seg="true"]:focus, QPushButton[seg="true"][hs="true"]:focus, QToolButton[thumb="true"]:focus {{
    border: 2px solid {TEXT};
}}
QPushButton:focus {{ padding: 5px 10px; }}
QPushButton[small="true"]:focus {{ padding: 3px 8px; }}
QPushButton[link="true"]:focus {{ padding: 3px 2px; }}
QPushButton[tab="true"]:focus {{ padding: 5px 9px; }}
QPushButton[seg="true"]:focus {{ padding: 4px 11px; }}
QToolButton[thumb="true"]:focus {{ padding: 2px 8px; }}
QPushButton[chip="true"]:focus {{ padding: 2px 7px; }}
QPushButton[primary="true"]:focus {{ background: #0f766a; color: #ffffff; }}
QComboBox, QLineEdit, QTextEdit, QPlainTextEdit {{
    background: {BG}; color: {TEXT}; border: 1px solid {FIELD_BORDER}; border-radius: 5px; padding: 4px 7px;
}}
QSpinBox {{ background: {BG}; color: {TEXT}; border: 1px solid {FIELD_BORDER}; border-radius: 5px; padding: 3px 5px; min-height: 1.5em; }}
QSpinBox::up-button, QSpinBox::down-button {{ width: 18px; border: none; background: transparent; }}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {{ background: {SURFACE2}; }}
QSpinBox::up-arrow {{ image: url("{UP.as_posix()}"); width: 9px; height: 9px; }}
QSpinBox::down-arrow {{ image: url("{DOWN.as_posix()}"); width: 9px; height: 9px; }}
QComboBox::drop-down {{ width: 20px; border: none; }}
QComboBox::down-arrow {{ image: url("{DOWN.as_posix()}"); width: 9px; height: 9px; }}
QSpinBox:disabled {{ color: #8796a6; }}
QComboBox QAbstractItemView, QMenu {{ background: {SURFACE}; color: {TEXT}; selection-background-color: #28504c; }}
QComboBox:disabled, QLineEdit:disabled, QCheckBox:disabled, QMenu::item:disabled {{ color: #8796a6; }}
QCheckBox {{ color: {TEXT}; spacing: 7px; padding: 2px; border: 1px solid transparent; }}
QCheckBox::indicator, QAbstractItemView::indicator {{
    width: 14px; height: 14px; border: 1px solid #8598ad; border-radius: 4px; background: {BG};
}}
QCheckBox::indicator:hover {{ border-color: {TEXT}; }}
QCheckBox::indicator:checked, QAbstractItemView::indicator:checked {{
    background: {ACCENT}; border-color: {ACCENT}; image: url("{TICK.as_posix()}");
}}
QCheckBox::indicator:disabled {{ border-color: #566477; }}
QCheckBox::indicator:checked:disabled {{ background: #566477; border-color: #566477; }}
QCheckBox:focus {{ border-color: {ACCENT}; }}
QComboBox:focus, QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus {{ border: 2px solid {ACCENT}; padding: 3px 6px; }}
QSpinBox:focus {{ border: 2px solid {ACCENT}; padding: 2px 4px; }}
QMenu {{ border: 1px solid {BORDER}; padding: 5px; }}
QMenu::item {{ padding: 6px 20px; border-radius: 4px; }}
QMenu::item:selected {{ background: #28504c; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px; }}
QTableWidget, QTreeWidget, QListWidget {{
    background: {BG}; alternate-background-color: #141b22; border: 1px solid {BORDER}; border-radius: 6px;
    color: {TEXT}; gridline-color: #28323c; selection-background-color: #254842;
}}
QTableWidget:focus, QTreeWidget:focus, QListWidget:focus {{ border-color: {ACCENT}; }}
QTableWidget QCheckBox {{ padding: 0; }}
QTableWidget QComboBox, QTableWidget QLineEdit {{ padding: 1px 4px; border-radius: 3px; }}
QTableWidget QComboBox:focus, QTableWidget QLineEdit:focus {{ padding: 0 3px; }}
ButtonList, ButtonList QHeaderView {{ font-size: {scaled(13)}px; }}
QTreeWidget::item:hover, QListWidget::item:hover, QTableWidget::item:hover {{ background: #233441; }}
QListWidget#plist {{ font-size: {scaled(13)}px; background: transparent; border-color: transparent; }}
QListWidget#plist:focus {{ border-color: {ACCENT}; }}
QListWidget#plist::item {{ padding: 8px 5px; border-radius: 5px; }}
QListWidget#plist::item:selected {{ background: #213d3d; color: {ACCENT}; border-left: 2px solid {ACCENT}; }}
QTableCornerButton::section {{ background: {SURFACE2}; border: 0; }}
QHeaderView {{ background: {BG}; }}
QHeaderView::section {{ background: {SURFACE2}; color: {MUTED}; border: 0; padding: 6px; }}
QTreeWidget::item, QTableWidget::item {{ padding: 3px 5px; }}
QTreeWidget::item:selected, QTableWidget::item:selected {{ background: #234643; color: {TEXT}; }}
QTableWidget::item:focus {{ border: 2px solid {ACCENT}; }}
QProgressBar {{ background: {SURFACE2}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 4px;
    min-height: 22px; text-align: center; }}
QProgressBar::chunk {{ background: #235851; border-radius: 4px; }}
QTabWidget::pane {{ padding: 6px; border: 1px solid {BORDER}; }}
QTabBar::tab {{ background: {SURFACE}; color: {MUTED}; border: 1px solid {BORDER}; padding: 6px 9px; }}
QTabBar::tab:selected {{ color: {ACCENT}; background: {SURFACE2}; border-bottom: 2px solid {ACCENT}; }}
QTabBar::tab:focus {{ border: 1px solid {TEXT}; border-bottom: 2px solid {ACCENT}; }}
QTabBar::scroller {{ width: 64px; }}
QTabBar QToolButton {{ background: {SURFACE2}; color: {TEXT}; border: 1px solid {BORDER}; }}
QTabBar QToolButton:hover {{ background: #344154; }}
QScrollArea {{ border: 2px solid transparent; }}
QScrollArea[ring="true"] {{ border-color: {ACCENT}; }}
QScrollBar:vertical {{ width: 12px; background: {BG}; }}
QScrollBar:horizontal {{ height: 12px; background: {BG}; }}
QScrollBar::handle {{ background: #566477; border-radius: 4px; margin: 2px; min-height: 24px; min-width: 24px; }}
QScrollBar::handle:hover {{ background: #899baf; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}
QToolTip {{ background: {SURFACE2}; color: {TEXT}; border: 1px solid #54667b; padding: 5px; }}
"""
