"""Start the editor: one instance per profile file, in the chosen layout."""

from __future__ import annotations

import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QApplication, QMessageBox,
)

from .gui_jobs import HardwareJob
from .profiles import ProfileStore
from .gui import MainWindow
from .gui_a import LayoutAWindow


def window_class(layout=None):
    """Layout A by default, or the classic editor with --layout classic or GILLETE_LAYOUT=classic."""
    import os
    choice = (layout or os.environ.get('GILLETE_LAYOUT', '')).strip().lower()
    if choice == 'classic':
        return MainWindow
    if choice in ('', 'a'):
        return LayoutAWindow
    raise ValueError(f'Unknown window layout: {choice} (use a or classic)')


def start(store=None, *, background=False, start_service=False, layout=None):
    from .gui_instance import EditorInstance
    window_type = window_class(layout)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("Gillete")
    if isinstance(app, QApplication):
        app.setDesktopFileName('org.gillete.Gillete')
    store = store or ProfileStore()
    instance = EditorInstance(store.path, app)
    window = None
    try:
        if not instance.claim(show=not background, start_service=start_service):
            return 0
        window = window_type(store)
        def requested(data):
            if data['show']:
                window.open_from_tray()
            if data['start_service']:
                window.service.start_at_login()
        instance.received.connect(requested)
        if background:
            window.in_sight(False)
            window.start_in_tray()
        else:
            window.show()
        if start_service:
            QTimer.singleShot(0, window.service.start_at_login)
        return app.exec()
    except (OSError, ValueError, RuntimeError) as error:
        import os
        if os.environ.get('QT_QPA_PLATFORM') != 'offscreen':
            QMessageBox.critical(None, 'Gillete could not start', str(error))
        raise
    finally:
        # Release single-instance ownership before waiting on non-hardware
        # background threads so relaunching does not stall behind a download.
        instance.close()
        # Dispose of the top-level widget before QApplication's shutdown walk.
        # Signal callbacks can otherwise keep its Python wrapper alive while
        # Qt is destroying its children (observed with Python 3.14/PySide 6.12).
        import shiboken6
        if window is not None:
            if getattr(window, 'discovery_timer', None) is not None:
                window.discovery_timer.stop()
            if getattr(window, 'images', None) is not None and hasattr(window.images, 'cancel'):
                window.images.cancel.set()
            window.service.shutdown_ui()
            # The event loop has stopped. Join every worker that deleting the
            # window would destroy, including jobs owned by either DPI card.
            for job in window.findChildren(HardwareJob):
                job.wait()
            shiboken6.delete(window)
        shiboken6.delete(instance)
