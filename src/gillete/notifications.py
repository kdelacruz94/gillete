"""Lightweight desktop OSD notifications over org.freedesktop.Notifications.

Uses GLib/Gio (already a hard dependency of Gillete) so notifications never
fork subprocesses and fail silently when no session bus or notification daemon
is available.
"""

from __future__ import annotations

import asyncio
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
        return 0
    try:
        from gi.repository import Gio, GLib  # ty: ignore[missing-module-member]
    except ImportError:
        return 0
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        hints = {
            'urgency': GLib.Variant('y', urgency),
            'transient': GLib.Variant('b', urgency < 2),
        }
        params = GLib.Variant(
            '(susssasa{sv}i)',
            (APP_NAME, int(replaces_id), icon, summary, body, [], hints, int(timeout_ms)),
        )
        result = bus.call_sync(
            'org.freedesktop.Notifications',
            '/org/freedesktop/Notifications',
            'org.freedesktop.Notifications',
            'Notify',
            params,
            GLib.VariantType('(u)'),
            Gio.DBusCallFlags.NONE,
            1000,
            None,
        )
        return int(result.unpack()[0])
    except Exception as error:
        logger.debug('Desktop notification skipped: %s', error)
        return 0


class Notifier:
    """Async desktop OSD dispatcher with per-category replace-IDs and battery hysteresis."""

    def __init__(self, *, enabled=None, sender=None):
        self._enabled = enabled if enabled is not None else (lambda: True)
        self._sender = sender or _dbus_notify
        self._ids: dict[str, int] = {}
        self._battery_state: dict[str, str] = {}
        self._tasks: set[asyncio.Task] = set()

    def is_enabled(self) -> bool:
        try:
            return bool(self._enabled())
        except Exception:
            return False

    def send(self, category: str, summary: str, body: str, *, timeout_ms: int = OSD_TIMEOUT_MS,
             urgency: int = 1, icon: str = APP_ICON):
        """Schedule a non-blocking OSD toast without ever delaying input routing."""
        if not self.is_enabled():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._deliver(category, summary, body, timeout_ms=timeout_ms,
                                              urgency=urgency, icon=icon))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _deliver(self, category: str, summary: str, body: str, *, timeout_ms: int,
                       urgency: int, icon: str):
        prev_id = self._ids.get(category, 0)
        try:
            new_id = await asyncio.to_thread(
                self._sender, summary, body, replaces_id=prev_id,
                timeout_ms=timeout_ms, urgency=urgency, icon=icon,
            )
            if isinstance(new_id, int) and new_id > 0:
                self._ids[category] = new_id
        except Exception as error:
            logger.debug('Desktop notification failed: %s', error)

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

    def check_battery(self, model: str, percent: int | None):
        """Send a single alert on crossing <= 20% or <= 5%, resetting with hysteresis."""
        if percent is None:
            return
        prev = self._battery_state.get(model, 'ok')
        if percent <= 5:
            if prev != 'critical':
                self._battery_state[model] = 'critical'
                self.send(f'battery:{model}', f'{MODEL_NAMES.get(model, model)} battery critical',
                          f'{percent}% remaining', timeout_ms=LOW_BATTERY_TIMEOUT_MS, urgency=2,
                          icon='battery-caution')
        elif percent <= 20:
            if prev == 'ok':
                self._battery_state[model] = 'low'
                self.send(f'battery:{model}', f'{MODEL_NAMES.get(model, model)} battery low',
                          f'{percent}% remaining', timeout_ms=LOW_BATTERY_TIMEOUT_MS, urgency=1,
                          icon='battery-low')
        elif percent >= 25:
            self._battery_state[model] = 'ok'
        elif percent >= 10 and prev == 'critical':
            self._battery_state[model] = 'low'

    async def close(self):
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            self._tasks.clear()
