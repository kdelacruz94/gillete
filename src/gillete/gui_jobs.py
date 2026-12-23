"""Mouse operations on a worker thread, reported back to the window that asked."""

from PySide6.QtCore import QThread, Signal


class HardwareJob(QThread):
    succeeded = Signal(object)
    failed = Signal(str)
    progress = Signal(str)

    def __init__(self, operation, parent, *, changes=True):
        """`changes` is False for an operation that only reads: quitting need not be refused for it."""
        super().__init__(parent)
        self.operation = operation
        self.changes = changes
        self.error = ''  # Why it failed, for a window that closes before the signal arrives.
        self.failure: Exception | None = None

    def run(self):
        try:
            self.succeeded.emit(self.operation())
        except Exception as error:
            self.failure = error
            self.error = str(error) or type(error).__name__
            self.failed.emit(self.error)
