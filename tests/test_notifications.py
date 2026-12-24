"""Desktop notifications: delivered over a private bus, and visible in the log when they cannot be."""
import asyncio
import logging
import threading

import pytest
from gi.repository import Gio, GLib

from gillete import notifications
from gillete.model import MODELS
from gillete.notifications import Notifier
from fake_logind import connect, private_bus

V2, V3 = MODELS


def run(*sends, sender, enabled=None):
    async def main():
        notifier = Notifier(sender=sender, enabled=enabled)
        for send in sends:
            send(notifier)
            await asyncio.gather(*notifier._tasks)
        await notifier.close()
    asyncio.run(main())


class Toasts:
    """Takes the place of the desktop, and remembers what it was asked to show."""

    def __init__(self):
        self.shown = []

    def __call__(self, summary, body, *, replaces_id, timeout_ms, urgency, icon):
        self.shown.append((summary, body, replaces_id, urgency))
        return len(self.shown)


@pytest.fixture
def toasts():
    return Toasts()


@pytest.mark.parametrize('capabilities, name', [(['body', 'body-markup'], 'R&amp;D &lt;b&gt;x&lt;/b&gt;'),
                                                (['body'], 'R&D <b>x</b>')])
def test_a_real_notification_daemon_receives_the_toast_with_names_as_plain_text(tmp_path, monkeypatch, capabilities, name):
    """A desktop that reads markup in the text would show an imported profile's name as a link."""
    received = []

    def answer(connection, message, incoming, _data):
        if not incoming or message.get_message_type() != Gio.DBusMessageType.METHOD_CALL:
            return message
        asked = message.get_member() == 'GetCapabilities'
        if not asked:
            received.append((message.get_member(), message.get_body().unpack()))
        reply = message.new_method_reply()
        reply.set_body(GLib.Variant('(as)', (capabilities,)) if asked else GLib.Variant('(u)', (7,)))
        connection.send_message(reply, Gio.DBusSendMessageFlags.NONE)
        return None
    with private_bus(tmp_path) as address:
        server, client = connect(address), connect(address)
        server.add_filter(answer, None)
        server.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus', 'RequestName',
                         GLib.Variant('(su)', ('org.freedesktop.Notifications', 0)), None, Gio.DBusCallFlags.NONE, 5000, None)
        monkeypatch.setenv('DBUS_SESSION_BUS_ADDRESS', address)
        monkeypatch.setattr(Gio, 'bus_get_sync', lambda *_: client)
        assert notifications._dbus_notify('Naga', 'Profile: R&D <b>x</b>', replaces_id=3, urgency=2) == 7
        for connection in (client, server):
            connection.close_sync(None)
    (member, (app, replaces, icon, summary, body, actions, hints, timeout)), = received
    assert (member, app, replaces, summary, body) == ('Notify', 'Gillete', 3, 'Naga', f'Profile: {name}')
    assert hints == {'urgency': 2, 'transient': False} and actions == [] and timeout == 1800 and icon == 'input-mouse'


def test_a_broken_setup_is_logged_once_and_again_after_it_worked(caplog, monkeypatch):
    monkeypatch.delenv('DBUS_SESSION_BUS_ADDRESS', raising=False)
    answers = iter([None, None, 4, None])

    def sender(*args, **options):
        answer = next(answers)
        return notifications._dbus_notify(*args, **options) if answer is None else answer
    caplog.set_level(logging.DEBUG, notifications.__name__)
    run(*[lambda notifier: notifier.notify_dpi(V2, (800, 800))] * 4, sender=sender)
    assert [(record.levelname, 'No desktop session bus' in record.message) for record in caplog.records] == [
        ('WARNING', True), ('DEBUG', True), ('WARNING', True)]


def test_a_newer_toast_replaces_the_older_one_of_its_kind(toasts):
    run(lambda n: n.notify_profile(V3, 'Game'), lambda n: n.notify_profile(V3, 'Work', pinned=True),
        lambda n: n.notify_dpi(V3, (800, 1600)), lambda n: n.notify_hypershift_toggle(V3, True), sender=toasts)
    assert [(body, replaces) for _, body, replaces, _ in toasts.shown] == [
        ('Profile: Game', 0), ('Profile: Work (pinned)', 1), ('Sensitivity: 800 × 1600 DPI', 0), ('HyperShift: ON', 0)]


def test_low_battery_is_told_once_per_level_until_it_was_charged(toasts):
    levels = (None, 50, 20, 18, 21, 20, 5, 3, 10, 4, 25, 20)
    run(*[lambda n, percent=percent: n.check_battery(V2, percent) for percent in levels], sender=toasts)
    assert [(summary.rsplit(' ', 1)[1], body, urgency) for summary, body, _, urgency in toasts.shown] == [
        ('low', '20% remaining', 1), ('critical', '5% remaining', 2),
        # Charged to 10% and drained again: once a mouse had been critical, this used to stay silent.
        ('critical', '4% remaining', 2),
        ('low', '20% remaining', 1)]


def test_nothing_is_sent_when_notifications_are_off(toasts):
    run(lambda n: n.notify_dpi(V2, (800, 800)), sender=toasts, enabled=lambda: False)
    assert toasts.shown == []


def test_toasts_faster_than_the_desktop_answers_do_not_pile_up(toasts):
    """The number of the first is not known yet when the next one comes. Another kind does not wait for it."""
    held = threading.Event()

    def slow(summary, body, **options):
        assert 'DPI' not in body or held.wait(15)
        return toasts(summary, body, **options)

    async def main():
        notifier = Notifier(sender=slow)
        for dpi in (400, 800, 1200):
            notifier.notify_dpi(V2, (dpi, dpi))
            await asyncio.sleep(.01)
        notifier.notify_profile(V2, 'Game')
        while not toasts.shown:
            await asyncio.sleep(.01)
        held.set()
        await asyncio.gather(*notifier._tasks)
        notifier.notify_dpi(V2, (1600, 1600))
        await asyncio.gather(*notifier._tasks)
    asyncio.run(main())
    assert [(body, replaces) for _, body, replaces, _ in toasts.shown] == [
        ('Profile: Game', 0), ('Sensitivity: 400 DPI', 0), ('Sensitivity: 1200 DPI', 2), ('Sensitivity: 1600 DPI', 3)]


def test_a_dropped_mouse_is_reported_until_it_is_dismissed(toasts):
    run(lambda n: n.notify_dropped(V3, 'Another remapper has it'), sender=toasts)
    assert toasts.shown == [('Naga V3 Pro: software control stopped', 'Another remapper has it', 0, 2)]
