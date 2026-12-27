"""Small widget helpers shared by the editors and their dialogs."""

from contextlib import contextmanager

from PySide6 import QtGui
from PySide6.QtCore import QItemSelectionModel, QPoint, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemDelegate, QComboBox, QDialog, QFrame, QInputDialog, QLabel, QLineEdit, QMenu,
                               QMessageBox, QPushButton, QScrollArea, QSpinBox, QTableWidget, QWidget)
import shiboken6


def restyle(widget, **properties):
    """Set properties the style sheet selects on, and apply the style again if one changed."""
    if all(widget.property(name) == value for name, value in properties.items()):
        return
    for name, value in properties.items():
        widget.setProperty(name, value)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def literal(value):
    """Text for a button, tab or menu entry, where Qt takes a single & as the mark of a shortcut."""
    return value.replace('&', '&&')


def asks_for_menu(event):
    """Whether a key press is the Menu key or Shift+F10. Qt sends the Menu key as a context menu event as well."""
    return event.key() == Qt.Key.Key_Menu or (event.key() == Qt.Key.Key_F10
                                              and event.modifiers() == Qt.KeyboardModifier.ShiftModifier)


class Table(QTableWidget):
    """The table every window and dialog uses.

    Tab leaves it, so nobody working from the keyboard is caught inside; the arrow keys move between
    cells. Enter activates the current cell and stops there: Qt would pass it on to the dialog, which
    would press its default button. menu_requested(row, column, position) is for the cell under the
    pointer, or from the keyboard for the current one. It scrolls by pixels, not by rows: a row can be
    taller than the table, such as a long command in the review of an import.
    """
    menu_requested = Signal(int, int, QPoint)

    def __init__(self, rows=0, columns=0, parent=None):
        super().__init__(rows, columns, parent)
        self.setTabKeyNavigation(False)
        self.setVerticalScrollMode(Table.ScrollMode.ScrollPerPixel)
        self.rows_in_sight = 0
        self.fitting = QTimer(self)
        self.fitting.setSingleShot(True)
        self.fitting.timeout.connect(self.resizeRowsToContents)

    def fit_rows(self):
        """Keep every row as tall as its text, measured once after any number of changes. A header set to
        ResizeToContents would measure all the rows again for each cell that is filled."""
        for changed in (self.horizontalHeader().sectionResized, self.model().dataChanged, self.model().rowsInserted):
            changed.connect(self.measure_rows)

    def measure_rows(self, *_changed):
        self.fitting.start(0)

    def keep_in_sight(self, rows):
        """In a page that scrolls: never get lower than this many rows. The page scrolls instead."""
        self.rows_in_sight = rows

    def sizeHint(self):
        hint = super().sizeHint()
        if self.rows_in_sight:
            row = max(self.verticalHeader().defaultSectionSize(), self.fontMetrics().lineSpacing() + 8)
            hint.setHeight(self.horizontalHeader().sizeHint().height() + 2 * self.frameWidth()
                           + row * min(max(self.rowCount(), 1), self.rows_in_sight))
        return hint

    def open_cell(self, row, column):
        """Edit a cell, or go to the box in it. For a table where Enter does that."""
        box = self.cellWidget(row, column)
        if box is not None:
            box.setFocus(Qt.FocusReason.OtherFocusReason)
        elif self.state() != Table.State.EditingState and (item := self.item(row, column)) is not None:
            self.editItem(item)

    def cell_editor(self):
        """The box a cell is being edited in, or None."""
        return self.indexWidget(self.currentIndex()) if self.state() == Table.State.EditingState else None

    def take_typing(self):
        """Put the text of a cell that is still being edited into the table. The user can go on typing there."""
        if (editor := self.cell_editor()) is not None:
            position = editor.cursorPosition() if isinstance(editor, QLineEdit) else None
            self.commitData(editor)
            if isinstance(editor, QLineEdit) and position is not None:
                editor.setCursorPosition(position)  # The table gave the text back to the box.

    def finish_typing(self):
        """The same, and close the cell."""
        if (editor := self.cell_editor()) is not None:
            self.commitData(editor)
            self.closeEditor(editor, QAbstractItemDelegate.EndEditHint.NoHint)

    def focusInEvent(self, event):
        if not self.currentIndex().isValid():
            # Qt would start in the first cell, and a box in that cell would take the focus from the table.
            cell = next(((row, column) for row in range(self.rowCount()) for column in range(self.columnCount())
                         if self.cellWidget(row, column) is None and not self.isRowHidden(row) and not self.isColumnHidden(column)), None)
            if cell is not None:
                self.selectionModel().setCurrentIndex(self.model().index(*cell), QItemSelectionModel.SelectionFlag.NoUpdate)
        super().focusInEvent(event)

    def contextMenuEvent(self, event):
        index = self.indexAt(self.viewport().mapFromGlobal(event.globalPos()))
        if index.isValid() and event.reason() != event.Reason.Keyboard:  # A key press asked already.
            self.menu_requested.emit(index.row(), index.column(), event.globalPos())

    def keyPressEvent(self, event):
        current = self.currentIndex()
        if asks_for_menu(event) and current.isValid():
            where = self.viewport().mapToGlobal(self.visualRect(current).center())
            self.menu_requested.emit(current.row(), current.column(), where)
            event.accept()
            return
        if self.scroll_within(current, event):
            event.accept()
            return
        super().keyPressEvent(event)
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.currentIndex().isValid():
            event.accept()

    def scroll_within(self, current, event):
        """Down and Up go through a row that is taller than the table before they leave it."""
        height, row = self.viewport().height(), self.visualRect(current)
        step = {Qt.Key.Key_Down: height // 2, Qt.Key.Key_PageDown: height,
                Qt.Key.Key_Up: -(height // 2), Qt.Key.Key_PageUp: -height}.get(Qt.Key(event.key()))
        if step is None or not current.isValid() or row.height() <= height or self.state() == Table.State.EditingState:
            return False
        unseen = row.bottom() + 1 - height if step > 0 else row.top()  # Below, or above as a negative number.
        if unseen * step <= 0:
            return False
        bar = self.verticalScrollBar()
        bar.setValue(bar.value() + (min(step, unseen) if step > 0 else max(step, unseen)))
        return True

    def setCellWidget(self, row, column, widget):
        """Put a box in a cell, and right after the box before it in the Tab order.

        Qt adds it at the end of the window's order, away from its row.
        """
        super().setCellWidget(row, column, widget)
        columns = self.columnCount()
        earlier = (self.cellWidget(*divmod(cell, columns)) for cell in range(row * columns + column - 1, -1, -1))
        QWidget.setTabOrder(next(filter(None, earlier), self), widget)


class ComboBox(QComboBox):
    """The list every window and dialog uses. Only a click or a key changes it.

    Qt changes one that happens to be under the pointer when the page is scrolled, and some of them
    save at once. Scrolling over it scrolls the page instead.

    On Linux, Qt gives a screen reader the chosen entry in place of the accessible name. The name is
    set as the description too, so the reader still says what the list is for.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def setAccessibleName(self, name):
        super().setAccessibleName(name)
        self.setAccessibleDescription(name)

    def wheelEvent(self, event):
        event.ignore()


class SavingComboBox(ComboBox):
    """One whose choice is saved at once; connect to `activated`.

    A key that would change the closed list opens it there instead: Enter chooses and Escape changes
    nothing. Otherwise every step of an arrow key would be a choice, and be saved.
    """

    def keyPressEvent(self, event):
        before = self.currentIndex()
        with QSignalBlocker(self):
            super().keyPressEvent(event)
            reached = self.currentIndex()
            self.setCurrentIndex(before)
        if reached != before:
            self.showPopup()
            self.view().setCurrentIndex(self.model().index(reached, self.modelColumn(), self.rootModelIndex()))


class SpinBox(QSpinBox):
    """The number box every window and dialog uses. The wheel changes it only while it has the focus."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def wheelEvent(self, event):
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


class ScrollArea(QScrollArea):
    """A page that scrolls. Tab stops on it only while there is something to scroll, and it shows that."""

    def __init__(self, widget, name):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAccessibleName(name)
        self.setWidget(widget)
        self.bars = self.verticalScrollBar(), self.horizontalScrollBar()
        for bar in self.bars:
            bar.rangeChanged.connect(self.range_changed)
        self.range_changed()

    def range_changed(self, *_range):
        scrolls = any(bar.maximum() > bar.minimum() for bar in self.bars)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if scrolls else Qt.FocusPolicy.ClickFocus)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        if event.reason() != Qt.FocusReason.ActiveWindowFocusReason:  # Then it is as it was.
            restyle(self, ring=event.reason() != Qt.FocusReason.MouseFocusReason)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if event.reason() != Qt.FocusReason.ActiveWindowFocusReason:
            restyle(self, ring=False)


class Problem(QLabel):
    """What is wrong in a dialog. Its text is what a screen reader reads, so it gets no other name."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setProperty('error', True)

    def show_message(self, message, field=None):
        """Show and announce it, and go to the field to correct. An empty message says it is resolved."""
        self.setText(message)
        if message:
            fit(self.window())
            announce(self, message, urgent=True)
            if field is not None:
                field.setFocus(Qt.FocusReason.OtherFocusReason)


class FocusReturn:
    """Gives the keyboard focus back to a control that was disabled while its change was made.

    Qt moves the focus on when a control is disabled. Nobody asked for that, so once the control can be
    used again it gets the focus back, unless the user has gone elsewhere meanwhile.
    """

    def __init__(self, area):
        self.area = area
        self.control = self.landed = None

    @contextmanager
    def leaving(self):
        """Around the change that takes the focus away from a control inside the area."""
        window = self.area.window()
        focused = window.focusWidget()
        yield
        if focused is not None and window.focusWidget() is not focused and self.area.isAncestorOf(focused):
            self.control, self.landed = focused, window.focusWidget()

    def back(self):
        control, landed, self.control, self.landed = self.control, self.landed, None, None
        if (control is not None and shiboken6.isValid(control) and control.isEnabled() and control.isVisible()
                and self.area.window().focusWidget() in (landed, None)):
            control.setFocus(Qt.FocusReason.OtherFocusReason)


@contextmanager
def handing_on(*pairs):
    """Around a change that takes one control of a pair away and brings the other, such as Enable and Disable.

    The focus goes to the other one. Qt would move it to whatever comes next.
    """
    focused = {pair: pair[0].window().focusWidget() for pair in pairs}
    yield
    for pair, widget in focused.items():
        if widget in pair and not (widget.isEnabled() and widget.isVisible()):
            other = pair[1 - pair.index(widget)]
            if other.isEnabled() and other.isVisible():
                other.setFocus(Qt.FocusReason.OtherFocusReason)


def tab_before(follower, widgets):
    """Give widgets that were just made the place in the Tab order they have on the screen: before this one."""
    previous = follower.previousInFocusChain()
    while previous is not follower and (previous in widgets or previous.focusPolicy() == Qt.FocusPolicy.NoFocus):
        previous = previous.previousInFocusChain()
    for widget in widgets:
        QWidget.setTabOrder(previous, widget)
        previous = widget


def first_in_tab_order(area):
    """The first control inside this area that Tab reaches."""
    widget = area.window()
    while not area.isAncestorOf(widget) or widget.focusPolicy() == Qt.FocusPolicy.NoFocus:
        widget = widget.nextInFocusChain()
    return widget


def fit(dialog, width=0, height=0):
    """Size a dialog so that nothing in it is cut off. Without a size it only grows.

    Qt keeps room for one line of a text that wraps. The other lines would take theirs from the
    fields around it.
    """
    if not isinstance(dialog, QDialog) or (layout := dialog.layout()) is None:
        return
    layout.activate()
    before = dialog.size() if dialog.testAttribute(Qt.WidgetAttribute.WA_Resized) else dialog.sizeHint()
    area = dialog.screen().availableGeometry()
    width = min(max(width or before.width(), layout.totalMinimumSize().width()), area.width() - 32)
    needed = layout.totalHeightForWidth(width) if layout.hasHeightForWidth() else layout.totalSizeHint().height()
    dialog.resize(width, min(max(height or before.height(), needed), area.height() - 56))


def run_dialog(dialog):
    """Show a dialog until it is closed; True when it was accepted. Its values can still be read right
    after, but it does not stay in memory with its parent window, which lives for the whole session."""
    fit(dialog)
    try:
        return dialog.exec() == QDialog.DialogCode.Accepted
    finally:
        dialog.deleteLater()


def ask_menu(menu, position):
    """Open a menu made for this one time. Returns the entry that was chosen, or None."""
    try:
        return menu.exec(position)
    finally:
        menu.deleteLater()


def empty_menu(menu):
    """Take everything out of a menu that is filled each time it opens. Qt would keep its submenus."""
    menu.clear()
    for submenu in menu.findChildren(QMenu, options=Qt.FindChildOption.FindDirectChildrenOnly):
        submenu.deleteLater()


def ask_name(parent, title, label, limit, current='', save=None):
    """A name, or '' when none was entered. One that is too long can be corrected. So can one that
    save(name) refused: it then said why and returned something false. The name is not typed twice."""
    name = current
    while True:
        name, accepted = QInputDialog.getText(parent, title, label, text=name)
        name = name.strip() if accepted else ''
        if len(name) > limit:
            QMessageBox.warning(parent, title, f'Use at most {limit} characters for the name.')
        elif not name or save is None or save(name):
            return name


def plain(message):
    """Text for a tooltip or a message box. Those show text with tags in it as HTML, and a profile from
    someone else can have any name."""
    return QtGui.Qt.convertFromPlainText(message) if QtGui.Qt.mightBeRichText(message) else message


def button(text, callback, layout):
    result = QPushButton(text)
    result.clicked.connect(callback)
    layout.addWidget(result)
    return result


def spin(value, low=1, high=3600000):
    widget = SpinBox()
    widget.setRange(low, high)
    widget.setValue(value)
    return widget


def report(label, message, *, error=False):
    """Show how an operation went. A screen reader says it, too: the label may be far from the focus."""
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(message)
    if message:
        announce(label, message, urgent=error)


def allow(button, label, message, allowed):
    """Whether a dialog's main button can be used, and why. Its going off is said, too, and each new reason."""
    news = not allowed and label.isVisible() and (button.isEnabled() or message != label.text())
    button.setEnabled(allowed)
    if news:
        report(label, message, error=True)
    else:
        label.setText(message)


def may_discard(parent, what):
    """Ask before a dialog closes without saving what was entered in it."""
    buttons = QMessageBox.StandardButton
    return QMessageBox.question(parent, 'Discard changes?', f'{what} here and not saved. Close anyway?',
                                buttons.Discard | buttons.Cancel, buttons.Cancel) == buttons.Discard


def announce(widget, message, *, urgent=False):
    """Have a screen reader say something that appeared without taking the focus."""
    if hasattr(QtGui, 'QAccessibleAnnouncementEvent'):
        event = QtGui.QAccessibleAnnouncementEvent(widget, message)
        politeness = QtGui.QAccessible.AnnouncementPoliteness
        event.setPoliteness(politeness.Assertive if urgent else politeness.Polite)
    else:  # Qt before 6.8
        widget.setAccessibleName(message)
        event = QtGui.QAccessibleEvent(widget, QtGui.QAccessible.Event.Alert)
    QtGui.QAccessible.updateAccessibility(event)
