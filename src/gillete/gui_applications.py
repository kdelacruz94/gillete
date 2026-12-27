"""Pick a running application without requiring compositor identifiers."""

from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox,
                              QHeaderView, QLabel, QLineEdit, QTableWidgetItem, QVBoxLayout)

from .gui_review import review_table, size_dialog
from .profiles import Rule, literal_pattern
from .gui_widgets import Table


class ApplicationPicker(QDialog):
    def __init__(self, windows, parent=None):
        super().__init__(parent)
        self.windows = sorted(windows, key=lambda w: (w.app_class.casefold(), w.title.casefold()))
        self.setWindowTitle('Choose a running game or program')
        size_dialog(self, 840, 430)
        layout = QVBoxLayout(self)
        text = QLabel('Select the application that should activate this profile when focused.\n'
                      'You can refine the rule or limit it to one mouse afterward.')
        text.setWordWrap(True)
        layout.addWidget(text)
        self.search = QLineEdit()
        self.search.setPlaceholderText('Find an application, window title or executable')
        self.search.setAccessibleName('Search running windows')
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.table = Table(len(self.windows), 3)
        review_table(self.table, 'Running windows')
        self.table.setHorizontalHeaderLabels(['Application', 'Window title', 'Executable'])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        for row, window in enumerate(self.windows):
            for column, value in enumerate((window.app_class, window.title, window.executable)):
                self.table.setItem(row, column, QTableWidgetItem(value))
        layout.addWidget(self.table)
        self.match_title = QCheckBox('Also match this window title')
        layout.addWidget(self.match_title)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.choose = choose = buttons.addButton('Add program rule', QDialogButtonBox.ButtonRole.AcceptRole)
        choose.setEnabled(bool(self.windows))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.empty = QLabel('No matching windows. Clear the search to see all windows.' if self.windows
                            else 'No selectable application windows are open.')
        layout.insertWidget(2, self.empty)
        self.search.textChanged.connect(self.filter_windows)
        self.table.cellActivated.connect(lambda *_: self.choose.click())
        self.filter_windows('')

    def filter_windows(self, query):
        terms = query.casefold().split()
        first = None
        for row, window in enumerate(self.windows):
            content = f'{window.app_class} {window.title} {window.executable}'.casefold()
            match = all(term in content for term in terms)
            self.table.setRowHidden(row, not match)
            if match and first is None:
                first = row
        self.empty.setVisible(first is None)
        self.choose.setEnabled(first is not None)
        if first is not None and (self.table.currentRow() < 0 or self.table.isRowHidden(self.table.currentRow())):
            self.table.selectRow(first)

    def rule(self, profile):
        index = self.table.currentRow()
        if not 0 <= index < len(self.windows) or self.table.isRowHidden(index):
            raise ValueError('Choose an application first')
        window = self.windows[index]
        return Rule(profile, app_class=literal_pattern(window.app_class),
                    title=literal_pattern(window.title) if self.match_title.isChecked() else '',
                    executable='' if window.app_class else literal_pattern(window.executable))
