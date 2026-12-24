"""Lightweight desktop OSD notifications over org.freedesktop.Notifications.

Uses GLib/Gio (already a hard dependency of Gillete) so notifications never
fork subprocesses. A desktop without a session bus or notification daemon gets
one log line, and the mice keep working.
"""

from __future__ import annotations

import asyncio
import html
import logging
import os

from .mapping_view import MODEL_NAMES

logger = logging.getLogger(__name__)

APP_NAME = 'Gillete'
APP_ICON = 'input-mouse'
OSD_TIMEOUT_MS = 1800
LOW_BATTERY_TIMEOUT_MS = 6000


def _dbus_notify(summary: str, body: str, *, replaces_id: int = 0, timeout_ms: int = OSD_TIMEOUT_MS,
                 urgency: int = 1, icon: str = APP_ICON) -> int:
    if not os.environ.get('DBUS_SESSION_BUS_ADDRESS'):
        raise OSError('No desktop session bus')
    from gi.repository import Gio, GLib  # ty: ignore[missing-module-member]
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def call(method, params, reply):
        return bus.call_sync('org.freedesktop.Notifications', '/org/freedesktop/Notifications',
                             'org.freedesktop.Notifications', method, params, GLib.VariantType(reply),
                             Gio.DBusCallFlags.NONE, 1000, None).unpack()[0]

    if 'body-markup' in call('GetCapabilities', None, '(as)'):
        body = html.escape(body, quote=False)  # A profile's name is text, whatever is in it.
    hints = {
        'urgency': GLib.Variant('y', urgency),
        'transient': GLib.Variant('b', urgency < 2),
    }
    params = GLib.Variant(
        '(susssasa{sv}i)',
        (APP_NAME, int(replaces_id), icon, summary, body, [], hints, int(timeout_ms)),
    )
    return int(call('Notify', params, '(u)'))


class Notifier:
    """Async desktop OSD dispatcher with per-category replace-IDs and battery hysteresis."""

    def __init__(self, *, enabled=None, sender=None):
        self._enabled = enabled if enabled is not None else (lambda: True)
        self._sender = sender or _dbus_notify
        self._ids: dict[str, int] = {}
        self._next: dict[str, tuple | None] = {}  # By category, while one is being sent: the newest that waits.
        self._battery_state: dict[str, str] = {}
        self._tasks: set[asyncio.Task] = set()
        self._reported = False  # One log line per run of failures, not one per toast.

    def send(self, category: str, summary: str, body: str, *, timeout_ms: int = OSD_TIMEOUT_MS,
             urgency: int = 1, icon: str = APP_ICON):
        """Schedule a non-blocking OSD toast without ever delaying input routing. Call it on the loop."""
        if not self._enabled():
            return
        sending = category in self._next
        self._next[category] = summary, body, {'timeout_ms': timeout_ms, 'urgency': urgency, 'icon': icon}
        if not sending:
            task = asyncio.get_running_loop().create_task(self._deliver(category))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _deliver(self, category: str):
        """One at a time, so that each replaces the one before it on the screen. Only the newest waits."""
        while (toast := self._next[category]) is not None:
            self._next[category] = None
            summary, body, options = toast
            try:
                new_id = await asyncio.to_thread(self._sender, summary, body, replaces_id=self._ids.get(category, 0), **options)
            except Exception as error:  # GLib errors share no useful base class.
                logger.log(logging.DEBUG if self._reported else logging.WARNING, 'Desktop notifications do not work: %s', error)
                self._reported = True
                continue
            self._reported = False
            if new_id > 0:
                self._ids[category] = new_id
        del self._next[category]

    def notify_profile(self, model: str, profile_name: str, *, pinned: bool = False):
        mode = ' (pinned)' if pinned else ''
        self.send(f'profile:{model}', MODEL_NAMES.get(model, model), f'Profile: {profile_name}{mode}')

    def notify_dpi(self, model: str, pair: tuple[int, int]):
        x, y = pair
        label = f'{x} DPI' if x == y else f'{x} × {y} DPI'
        self.send(f'dpi:{model}', MODEL_NAMES.get(model, model), f'Sensitivity: {label}')

    def notify_hypershift_toggle(self, model: str, active: bool):
        self.send(f'hypershift:{model}', MODEL_NAMES.get(model, model),
                  'HyperShift: ON' if active else 'HyperShift: OFF')

    def notify_dropped(self, model: str, error: str):
        """The service gave up on a mouse; nothing it was assigned works until someone looks."""
        self.send(f'dropped:{model}', f'{MODEL_NAMES.get(model, model)}: software control stopped', error, urgency=2)

    def notify_given_back(self, reason: str):
        """No stop chord, so the service let go of the mice until it has one."""
        self.send('given-back', 'Gillete: software control paused',
                  f'{reason}. The mice work without Gillete until the shortcut is back.', urgency=2)

    def check_battery(self, model: str, percent: int | None):
        """One alert when the charge falls to 20%, and one more at 5%.

        A reading can waver by a few percent, so an alert is armed again only
        by a clear rise: 10% for the critical one, 25% for the low one.
        """
        if percent is None:
            return
        before = self._battery_state.get(model, 'ok')
        if percent <= 5:
            state = 'critical'
        elif before == 'critical' and percent < 10:
            state = 'critical'
        elif percent <= 20 or before != 'ok' and percent < 25:
            state = 'low'
        else:
            state = 'ok'
        self._battery_state[model] = state
        if (before, state) in (('ok', 'low'), ('ok', 'critical'), ('low', 'critical')):
            self.send(f'battery:{model}', f'{MODEL_NAMES.get(model, model)} battery {state}', f'{percent}% remaining',
                      timeout_ms=LOW_BATTERY_TIMEOUT_MS, urgency=2 if state == 'critical' else 1,
                      icon='battery-caution' if state == 'critical' else 'battery-low')

    async def close(self):
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            self._tasks.clear()
