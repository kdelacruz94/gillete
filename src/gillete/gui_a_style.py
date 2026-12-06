"""Colours and the style sheet of the layout A window (dark, as in the wireframe)."""

from PySide6.QtGui import QColor, QPalette

BG, SURFACE, SURFACE2, BORDER = '#1d1e21', '#26282c', '#2d3034', '#3a3d42'
TEXT, MUTED, ACCENT, HYPERSHIFT = '#e8e8e8', '#a0a4aa', '#7fb3ff', '#e0a84a'
FROM_MOUSE, ALT, ERROR = '#8a8e94', '#7d8187', '#ff6b6b'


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
                        (QPalette.ColorRole.ToolTipText, TEXT), (QPalette.ColorRole.Highlight, '#3d5a80'),
                        (QPalette.ColorRole.HighlightedText, TEXT), (QPalette.ColorRole.PlaceholderText, MUTED),
                        (QPalette.ColorRole.Link, ACCENT), (QPalette.ColorRole.Mid, BORDER),
                        (QPalette.ColorRole.Light, '#4a4e55'), (QPalette.ColorRole.Midlight, '#3f4247'),
                        (QPalette.ColorRole.Dark, '#141517'), (QPalette.ColorRole.Shadow, '#000000')):
        result.setColor(role, QColor(value))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        result.setColor(QPalette.ColorGroup.Disabled, role, QColor('#6b6f75'))
    return result


# Base colours for every widget; cards, the top bar and the toast keep their own background.
BASE = f"""
LayoutAWindow, LayoutAWindow QWidget {{ background: {BG}; color: {TEXT}; }}
LayoutAWindow QDialog, LayoutAWindow QDialog QWidget {{ background: {SURFACE}; }}
QLabel {{ background: transparent; }}
QFrame#card QWidget, QFrame#topbar QWidget, QFrame#toast QWidget, QFrame#banner QWidget {{ background: transparent; }}
"""

COMPONENTS = f"""
QLabel[muted="true"] {{ color: {MUTED}; }}
QLabel[small="true"] {{ font-size: 12px; }}
QLabel[heading="true"] {{ font-weight: 600; font-size: 14px; }}
QLabel[title="true"] {{ font-weight: 600; font-size: 16px; }}
QLabel[hsline="true"] {{ color: {HYPERSHIFT}; font-size: 12px; }}
QFrame#topbar {{ background: {SURFACE}; border-bottom: 1px solid {BORDER}; }}
QFrame#subtabs {{ border-bottom: 1px solid {BORDER}; }}
QFrame#card {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 6px; }}
QFrame#banner {{ background: rgba(224,168,74,0.08); border-left: 3px solid {HYPERSHIFT}; }}
QFrame#banner[info="true"] {{ background: rgba(127,179,255,0.08); border-left: 3px solid {ACCENT}; }}
QFrame#banner[error="true"] {{ background: rgba(255,107,107,0.10); border-left: 3px solid {ERROR}; }}
QFrame#toast {{ background: #33363b; border: 1px solid #4a4e55; border-radius: 6px; }}
QFrame#pic {{ border: 2px solid transparent; border-radius: 8px; }}
QFrame#pic[hs="true"] {{ border-color: {HYPERSHIFT}; }}
QPushButton {{ background: {SURFACE2}; border: 1px solid {BORDER}; border-radius: 4px; padding: 5px 12px; color: {TEXT}; }}
QPushButton:hover {{ border-color: #55595f; }}
QPushButton:disabled {{ color: #6b6f75; }}
QPushButton[primary="true"] {{ background: {ACCENT}; border-color: {ACCENT}; color: #111; font-weight: 600; }}
QPushButton[small="true"] {{ padding: 2px 8px; font-size: 12px; }}
QPushButton[link="true"] {{ background: transparent; border: 2px solid transparent; border-radius: 3px; padding: 0;
    color: {ACCENT}; text-align: left; }}
QPushButton[link="true"]:hover {{ text-decoration: underline; border-color: transparent; }}
QPushButton[tab="true"] {{ background: transparent; border: 2px solid transparent; border-radius: 4px; padding: 4px 12px;
    color: {MUTED}; }}
QPushButton[tab="true"]:hover {{ border-color: transparent; }}
QPushButton[tab="true"]:checked {{ background: {SURFACE2}; color: {TEXT}; border-bottom: 2px solid {ACCENT}; }}
QPushButton[seg="true"] {{ background: transparent; border: 1px solid {BORDER}; border-radius: 0; padding: 5px 16px; color: {MUTED}; }}
QPushButton[seg="true"]:checked {{ background: {SURFACE2}; color: {TEXT}; border-bottom: 2px solid {ACCENT}; }}
QPushButton[seg="true"][hs="true"]:checked {{ color: {HYPERSHIFT}; border-bottom: 2px solid {HYPERSHIFT}; }}
QPushButton:focus {{ border: 2px solid {ACCENT}; padding: 4px 11px; }}
QPushButton[small="true"]:focus {{ padding: 1px 7px; }}
QPushButton[primary="true"]:focus {{ border-color: {TEXT}; }}
QPushButton[link="true"]:focus {{ border-color: {ACCENT}; padding: 0; }}
QPushButton[tab="true"]:focus {{ border: 2px solid {ACCENT}; padding: 4px 12px; }}
QPushButton[seg="true"]:focus {{ border: 2px solid {ACCENT}; padding: 4px 15px; }}
QToolButton[thumb="true"] {{ background: transparent; border: 1px solid {BORDER}; border-radius: 4px; padding: 4px 8px; }}
QToolButton[thumb="true"]:checked {{ border-color: {ACCENT}; }}
QPushButton[chip="true"] {{ background: transparent; padding: 3px 8px; font-size: 12px; }}
QPushButton[chip="true"]:focus {{ padding: 2px 7px; }}
QToolButton[thumb="true"]:focus {{ border: 2px solid {ACCENT}; padding: 3px 7px; }}
QComboBox, QLineEdit, QSpinBox, QTextEdit {{ background: {BG}; border: 1px solid {BORDER}; border-radius: 4px; padding: 3px 6px; }}
QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled {{ color: #6b6f75; }}
QComboBox QAbstractItemView {{ background: {SURFACE}; selection-background-color: {SURFACE2}; }}
QCheckBox::indicator {{ width: 13px; height: 13px; border: 1px solid #6b6f75; border-radius: 3px; background: {BG}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QCheckBox::indicator:disabled {{ border-color: {BORDER}; }}
QTableWidget, QTreeWidget, QListWidget {{ background: {BG}; border: 1px solid {BORDER}; border-radius: 4px;
    gridline-color: #2c2e32; }}
QTableWidget:focus, QTreeWidget:focus, QListWidget:focus {{ border: 2px solid {ACCENT}; }}
QListWidget#plist {{ background: transparent; border: 0; }}
QListWidget#plist:focus {{ border: 2px solid {ACCENT}; }}
QListWidget#plist::item {{ padding: 7px 8px; border-radius: 4px; }}
QListWidget#plist::item:selected {{ background: {SURFACE2}; color: {TEXT}; border-left: 2px solid {ACCENT}; }}
QHeaderView::section {{ background: {SURFACE}; color: {MUTED}; border: 0; border-bottom: 1px solid {BORDER}; padding: 4px 8px; }}
QTreeWidget::item, QTableWidget::item {{ padding: 2px 4px; }}
QTreeWidget::item:selected, QTableWidget::item:selected {{ background: rgba(127,179,255,0.18); color: {TEXT}; }}
QTabWidget::pane {{ border: 1px solid {BORDER}; }}
QTabBar::tab {{ background: {SURFACE}; color: {MUTED}; padding: 5px 12px; border: 1px solid {BORDER}; }}
QTabBar::tab:selected {{ color: {TEXT}; background: {SURFACE2}; }}
QScrollArea {{ border: 0; }}
QToolTip {{ background: {SURFACE}; color: {TEXT}; border: 1px solid {BORDER}; }}
"""


def prefixed(rules, prefix):
    """Repeat rules under a container so they outrank its 'transparent children' rule."""
    out = []
    for line in rules.strip().splitlines():
        if '{' in line and not line.startswith(' '):
            selectors, rest = line.split('{', 1)
            line = ', '.join(prefix + part.strip() for part in selectors.split(',')) + ' {' + rest
        elif line.rstrip().endswith(',') and not line.startswith(' '):
            line = ', '.join(prefix + part.strip() for part in line.rstrip(', ').split(',')) + ','
        out.append(line)
    return '\n'.join(out)


SHEET = BASE + COMPONENTS + '\n'.join(prefixed(COMPONENTS, prefix) for prefix in (
    'QFrame#card ', 'QFrame#topbar ', 'QFrame#toast ', 'QFrame#banner ', 'LayoutAWindow QDialog '))
