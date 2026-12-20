"""Hardening tests for the authenticated logind PrepareForSleep watcher."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from gillete.model import MODELS
from gillete.profiles import ProfileStore
from gillete.service import Daemon
from gillete.sleep_watcher import (
    ClosedEvent,
    DBUS_BUS_NAME,
    DBUS_INTERFACE,
    DBUS_PATH,
    LOGIN1_BUS_NAME,
    LOGIN1_MANAGER_INTERFACE,
    LOGIN1_PATH,
    NAME_OWNER_CHANGED,
    PREPARE_FOR_SLEEP,
    NameOwnerChangedEvent,
    PrepareForSleepEvent,
    ReadyEvent,
    SleepMonitorEvent,
    SleepSignalGuard,
)


def test_guard_rejects_unverified_and_spoofed_senders():
    guard = SleepSignalGuard(owner=':1.7')

    # Wrong unique bus name (another local peer)
    assert guard.handle_prepare_for_sleep(
        sender=':1.999', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
        member=PREPARE_FOR_SLEEP, params=(True,),
    ) is None
    # Well-known name string instead of broker-stamped unique name
    assert guard.handle_prepare_for_sleep(
        sender=LOGIN1_BUS_NAME, path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
        member=PREPARE_FOR_SLEEP, params=(True,),
    ) is None
    # Empty / None / whitespace sender
    for bad_sender in (None, '', ':', ':1.7 extra'):
        assert guard.handle_prepare_for_sleep(
            sender=bad_sender, path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
            member=PREPARE_FOR_SLEEP, params=(True,),
        ) is None

    assert not guard.suspended
    assert guard.rejected == 6


def test_guard_rejects_when_owner_is_unknown():
    guard = SleepSignalGuard(owner=None)
    assert guard.handle_prepare_for_sleep(
        sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
        member=PREPARE_FOR_SLEEP, params=(True,),
    ) is None
    assert not guard.suspended
    assert guard.rejected == 1

    # Non-unique owner seed is also rejected.
    assert not guard.set_owner('org.freedesktop.login1')
    assert guard.owner is None
    assert guard.rejected == 2


def test_guard_rejects_wrong_header_unicast_and_malformed_payload():
    guard = SleepSignalGuard(owner=':1.7')

    # Unicast destination directly targeting the watcher connection
    assert guard.handle_prepare_for_sleep(
        sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
        member=PREPARE_FOR_SLEEP, params=(True,), destination=':1.42',
    ) is None
    # Wrong path, interface, or member
    assert guard.handle_prepare_for_sleep(
        sender=':1.7', path='/org/freedesktop/login1/spoof', interface=LOGIN1_MANAGER_INTERFACE,
        member=PREPARE_FOR_SLEEP, params=(True,),
    ) is None
    assert guard.handle_prepare_for_sleep(
        sender=':1.7', path=LOGIN1_PATH, interface='org.example.FakeManager',
        member=PREPARE_FOR_SLEEP, params=(True,),
    ) is None
    assert guard.handle_prepare_for_sleep(
        sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
        member='NotPrepareForSleep', params=(True,),
    ) is None
    # Malformed payloads: empty, wrong arity, int (bool subclass trap), string
    for bad_params in ((), (True, False), (1,), (0,), ('true',), (None,)):
        assert guard.handle_prepare_for_sleep(
            sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
            member=PREPARE_FOR_SLEEP, params=bad_params,
        ) is None

    assert not guard.suspended
    assert guard.rejected == 10


def test_guard_tracks_authenticated_name_owner_changes_and_rejects_spoofed_hijack():
    guard = SleepSignalGuard(owner=':1.7')

    # Attacker tries to hijack owner by sending a spoofed NameOwnerChanged
    assert not guard.handle_name_owner_changed(
        sender=':1.999', path=DBUS_PATH, interface=DBUS_INTERFACE,
        member=NAME_OWNER_CHANGED, params=(LOGIN1_BUS_NAME, ':1.7', ':1.999'),
    )
    assert guard.owner == ':1.7'

    # Wrong path/interface/member/arity/owner format are all rejected
    assert not guard.handle_name_owner_changed(
        sender=DBUS_BUS_NAME, path='/wrong', interface=DBUS_INTERFACE,
        member=NAME_OWNER_CHANGED, params=(LOGIN1_BUS_NAME, ':1.7', ':1.8'),
    )
    assert not guard.handle_name_owner_changed(
        sender=DBUS_BUS_NAME, path=DBUS_PATH, interface=DBUS_INTERFACE,
        member=NAME_OWNER_CHANGED, params=(LOGIN1_BUS_NAME, ':1.7'),
    )
    assert not guard.handle_name_owner_changed(
        sender=DBUS_BUS_NAME, path=DBUS_PATH, interface=DBUS_INTERFACE,
        member=NAME_OWNER_CHANGED, params=(LOGIN1_BUS_NAME, ':1.7', 'org.example.NotUnique'),
    )
    assert guard.owner == ':1.7'

    # Legitimate bus-daemon ownership transfer (e.g. logind restart)
    assert guard.handle_name_owner_changed(
        sender=DBUS_BUS_NAME, path=DBUS_PATH, interface=DBUS_INTERFACE,
        member=NAME_OWNER_CHANGED, params=(LOGIN1_BUS_NAME, ':1.7', ':1.8'),
    )
    assert guard.owner == ':1.8'

    # Ex-owner can no longer trigger suspend
    assert guard.handle_prepare_for_sleep(
        sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
        member=PREPARE_FOR_SLEEP, params=(True,),
    ) is None
    assert not guard.suspended

    # New owner is accepted
    assert guard.handle_prepare_for_sleep(
        sender=':1.8', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
        member=PREPARE_FOR_SLEEP, params=(True,),
    ) is True
    assert guard.suspended

    # Ownership loss clears owner so signals are blocked until a new owner appears
    assert guard.handle_name_owner_changed(
        sender=DBUS_BUS_NAME, path=DBUS_PATH, interface=DBUS_INTERFACE,
        member=NAME_OWNER_CHANGED, params=(LOGIN1_BUS_NAME, ':1.8', ''),
    )
    assert guard.owner is None
    assert guard.handle_prepare_for_sleep(
        sender=':1.8', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
        member=PREPARE_FOR_SLEEP, params=(False,),
    ) is None
    assert guard.suspended


def test_guard_enforces_state_transitions():
    guard = SleepSignalGuard(owner=':1.7', suspended=False)

    # Spurious wake while not suspended is ignored
    assert guard.handle_prepare_for_sleep(
        sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
        member=PREPARE_FOR_SLEEP, params=(False,),
    ) is None
    assert not guard.suspended

    # Valid sleep
    assert guard.handle_prepare_for_sleep(
        sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
        member=PREPARE_FOR_SLEEP, params=(True,),
    ) is True
    assert guard.suspended

    # Duplicate sleep while already suspended is ignored
    assert guard.handle_prepare_for_sleep(
        sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
        member=PREPARE_FOR_SLEEP, params=(True,),
    ) is None
    assert guard.suspended

    # Valid wake
    assert guard.handle_prepare_for_sleep(
        sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
        member=PREPARE_FOR_SLEEP, params=(False,),
    ) is False
    assert not guard.suspended


def test_daemon_watch_sleep_rejects_spoofed_and_spurious_signals_without_side_effects(tmp_path):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        model = MODELS[0]
        daemon.requested.add(model)
        stop = asyncio.Event()
        daemon.sessions[model] = SimpleNamespace(stop_requested=stop)
        daemon.snapshots[model] = SimpleNamespace(id='snap')
        daemon.retry_at[model] = 9999.0
        daemon.retry_counts[model] = 5
        releases = 0

        async def record_release(label):
            nonlocal releases
            releases += 1
            return []

        daemon.release_engines = record_release

        queue: asyncio.Queue[SleepMonitorEvent] = asyncio.Queue()

        class FakeMonitor:
            closed = False

            async def events(self):
                while True:
                    event = await queue.get()
                    yield event
                    if isinstance(event, ClosedEvent):
                        return

            async def close(self):
                self.closed = True

        monitor = FakeMonitor()
        daemon.sleep_monitor_factory = lambda: monitor
        task = asyncio.create_task(daemon.watch_sleep())
        try:
            # Signal before ReadyEvent is rejected
            queue.put_nowait(PrepareForSleepEvent(
                sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
                member=PREPARE_FOR_SLEEP, params=(True,),
            ))
            queue.put_nowait(ReadyEvent(owner=':1.7'))
            # Spoofed sender
            queue.put_nowait(PrepareForSleepEvent(
                sender=':1.999', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
                member=PREPARE_FOR_SLEEP, params=(True,),
            ))
            # Unicast spoofed signal even with matching sender
            queue.put_nowait(PrepareForSleepEvent(
                sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
                member=PREPARE_FOR_SLEEP, params=(True,), destination=':1.50',
            ))
            # Spoofed NameOwnerChanged attempting hijack
            queue.put_nowait(NameOwnerChangedEvent(
                sender=':1.999', path=DBUS_PATH, interface=DBUS_INTERFACE,
                member=NAME_OWNER_CHANGED, params=(LOGIN1_BUS_NAME, ':1.7', ':1.999'),
            ))
            queue.put_nowait(PrepareForSleepEvent(
                sender=':1.999', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
                member=PREPARE_FOR_SLEEP, params=(True,),
            ))
            # Spurious wake while not suspended must not clear backoff timers
            queue.put_nowait(PrepareForSleepEvent(
                sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
                member=PREPARE_FOR_SLEEP, params=(False,),
            ))

            async with asyncio.timeout(1):
                while daemon.sleep_guard.rejected < 6:
                    await asyncio.sleep(0.005)

            assert daemon.sleep_monitor_ready
            assert not daemon.suspended
            assert not stop.is_set()
            assert releases == 0
            assert model in daemon.snapshots
            assert daemon.retry_at[model] == 9999.0
            assert daemon.retry_counts[model] == 5

            # Now a genuine suspend followed by duplicate suspend
            queue.put_nowait(PrepareForSleepEvent(
                sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
                member=PREPARE_FOR_SLEEP, params=(True,),
            ))
            queue.put_nowait(PrepareForSleepEvent(
                sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
                member=PREPARE_FOR_SLEEP, params=(True,),
            ))
            await asyncio.wait_for(stop.wait(), 1)
            async with asyncio.timeout(1):
                while daemon.sleep_guard.rejected < 7:
                    await asyncio.sleep(0.005)
            assert daemon.suspended
            assert releases == 1
            assert not daemon.snapshots

            # Ownership transfer on logind restart, old owner wake rejected, new owner wake accepted
            queue.put_nowait(NameOwnerChangedEvent(
                sender=DBUS_BUS_NAME, path=DBUS_PATH, interface=DBUS_INTERFACE,
                member=NAME_OWNER_CHANGED, params=(LOGIN1_BUS_NAME, ':1.7', ':1.8'),
            ))
            queue.put_nowait(PrepareForSleepEvent(
                sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
                member=PREPARE_FOR_SLEEP, params=(False,),
            ))
            async with asyncio.timeout(1):
                while daemon.sleep_guard.rejected < 8:
                    await asyncio.sleep(0.005)
            assert daemon.suspended

            queue.put_nowait(PrepareForSleepEvent(
                sender=':1.8', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
                member=PREPARE_FOR_SLEEP, params=(False,),
            ))
            async with asyncio.timeout(1):
                while daemon.suspended:
                    await asyncio.sleep(0.005)
            assert daemon.retry_at[model] == 0
            assert model not in daemon.retry_counts
        finally:
            queue.put_nowait(ClosedEvent())
            with pytest.raises(RuntimeError, match='Suspend monitor disconnected'):
                await task
        assert monitor.closed
        assert not daemon.sleep_monitor_ready
        assert not daemon.requested

    asyncio.run(check())


def test_daemon_watch_sleep_honors_initial_preparing_for_sleep_state(tmp_path):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        model = MODELS[0]
        daemon.requested.add(model)
        stop = asyncio.Event()
        daemon.sessions[model] = SimpleNamespace(stop_requested=stop)
        queue: asyncio.Queue[SleepMonitorEvent] = asyncio.Queue()

        class FakeMonitor:
            async def events(self):
                while True:
                    event = await queue.get()
                    yield event
                    if isinstance(event, ClosedEvent):
                        return

            async def close(self):
                pass

        daemon.sleep_monitor_factory = FakeMonitor
        task = asyncio.create_task(daemon.watch_sleep())
        try:
            queue.put_nowait(ReadyEvent(owner=':1.7', suspended=True))
            await asyncio.wait_for(stop.wait(), 1)
            assert daemon.sleep_monitor_ready and daemon.suspended
            queue.put_nowait(PrepareForSleepEvent(
                sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
                member=PREPARE_FOR_SLEEP, params=(False,),
            ))
            async with asyncio.timeout(1):
                while daemon.suspended:
                    await asyncio.sleep(0.005)
            assert not daemon.suspended
        finally:
            queue.put_nowait(ClosedEvent())
            with pytest.raises(RuntimeError, match='Suspend monitor disconnected'):
                await task

    asyncio.run(check())


def test_gio_sleep_monitor_rejects_live_dbus_spoofs_and_tracks_owner_transfer(tmp_path):
    if shutil.which('dbus-run-session') is None:
        pytest.skip('dbus-run-session is not installed')

    program = '''
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
import gi
gi.require_version('Gio', '2.0')
gi.require_version('GLib', '2.0')
from gi.repository import Gio, GLib

from gillete.model import MODELS
from gillete.profiles import ProfileStore
from gillete.service import Daemon
from gillete.sleep_watcher import GioSleepMonitor, LOGIN1_MANAGER_INTERFACE, LOGIN1_PATH

BUS_NAME = 'org.gillete.TestLogin1'

async def main():
    root = Path(sys.argv[1])
    addr = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
    flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION

    owner1 = Gio.DBusConnection.new_for_address_sync(addr, flags, None, None)
    owner2 = Gio.DBusConnection.new_for_address_sync(addr, flags, None, None)
    spoofer = Gio.DBusConnection.new_for_address_sync(addr, flags, None, None)

    spoofer.call_sync(
        'org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
        'RequestName', GLib.Variant('(su)', (BUS_NAME, 0)),
        GLib.VariantType('(u)'), Gio.DBusCallFlags.NONE, 2000, None,
    )

    # Transfer the name while the initial property call is outstanding. A
    # delayed True from the previous owner must not suspend the new session.
    original_call = Gio.DBusConnection.call_sync
    transferred = False

    def call_with_transfer(conn, destination, path, interface, method, *args):
        nonlocal transferred
        if method == 'Get' and path == LOGIN1_PATH and not transferred:
            transferred = True
            bus = ('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus')
            options = (GLib.VariantType('(u)'), Gio.DBusCallFlags.NONE, 2000, None)
            original_call(spoofer, *bus, 'ReleaseName', GLib.Variant('(s)', (BUS_NAME,)), *options)
            original_call(owner1, *bus, 'RequestName', GLib.Variant('(su)', (BUS_NAME, 0)), *options)
            # Fence incoming traffic on the watcher before supplying the stale reply.
            original_call(conn, *bus, 'GetNameOwner', GLib.Variant('(s)', (BUS_NAME,)),
                          GLib.VariantType('(s)'), Gio.DBusCallFlags.NONE, 2000, None)
            return GLib.Variant('(v)', (GLib.Variant('b', True),))
        return original_call(conn, destination, path, interface, method, *args)

    Gio.DBusConnection.call_sync = call_with_transfer
    daemon = Daemon(ProfileStore(root / 'profiles.json'))
    model = MODELS[0]
    daemon.requested.add(model)
    stop = asyncio.Event()
    daemon.sessions[model] = SimpleNamespace(stop_requested=stop)
    monitor = GioSleepMonitor(bus_address=addr, bus_name=BUS_NAME)
    daemon.sleep_monitor_factory = lambda: monitor

    task = asyncio.create_task(daemon.watch_sleep())
    try:
        async with asyncio.timeout(3):
            while not daemon.sleep_monitor_ready:
                await asyncio.sleep(0.01)
        assert daemon.sleep_guard.owner == owner1.get_unique_name()
        assert transferred and not stop.is_set()
        assert monitor.unique_name is not None

        # 1. Spoofer sends broadcast PrepareForSleep(true)
        spoofer.emit_signal(None, LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE, 'PrepareForSleep', GLib.Variant('(b)', (True,)))
        # 2. Spoofer sends unicast PrepareForSleep(true) directly to watcher unique name
        spoofer.emit_signal(monitor.unique_name, LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE, 'PrepareForSleep', GLib.Variant('(b)', (True,)))
        # 3. Spoofer sends multiline-string injection directly to watcher
        injected = (
            'line1\\n'
            f'signal time=1 sender={owner1.get_unique_name()} -> destination=(null destination) '
            f'serial=1 path={LOGIN1_PATH}; interface={LOGIN1_MANAGER_INTERFACE}; member=PrepareForSleep\\n'
            '   boolean true'
        )
        spoofer.emit_signal(monitor.unique_name, '/spoof', 'org.example.Inject', 'Msg', GLib.Variant('(s)', (injected,)))
        # 4. Spoofer sends fake NameOwnerChanged directly to watcher
        spoofer.emit_signal(
            monitor.unique_name, '/org/freedesktop/DBus', 'org.freedesktop.DBus',
            'NameOwnerChanged', GLib.Variant('(sss)', (BUS_NAME, owner1.get_unique_name(), spoofer.get_unique_name())),
        )
        spoofer.flush_sync(None)
        await asyncio.sleep(0.15)
        assert not daemon.suspended
        assert not stop.is_set()
        assert daemon.sleep_guard.owner == owner1.get_unique_name()

        # Gio's high-level callbacks omit the destination and unpack nested variants.
        # Even the genuine owner must send a broadcast with exactly signature b.
        owner1.emit_signal(monitor.unique_name, LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE,
                           'PrepareForSleep', GLib.Variant('(b)', (True,)))
        owner1.emit_signal(None, LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE,
                           'PrepareForSleep', GLib.Variant('(v)', (GLib.Variant('b', True),)))
        # A real, redundant wake acts as an ordered barrier on the same connection.
        rejected = daemon.sleep_guard.rejected
        owner1.emit_signal(None, LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE,
                           'PrepareForSleep', GLib.Variant('(b)', (False,)))
        owner1.flush_sync(None)
        async with asyncio.timeout(2):
            while daemon.sleep_guard.rejected == rejected and not stop.is_set():
                await asyncio.sleep(0.01)
        assert not stop.is_set() and not daemon.suspended

        # 5. Real owner1 sends PrepareForSleep(true) -> must suspend
        owner1.emit_signal(None, LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE, 'PrepareForSleep', GLib.Variant('(b)', (True,)))
        owner1.flush_sync(None)
        await asyncio.wait_for(stop.wait(), 2)
        assert daemon.suspended

        # 6. Ownership transfers from owner1 to owner2
        owner1.call_sync(
            'org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
            'ReleaseName', GLib.Variant('(s)', (BUS_NAME,)),
            GLib.VariantType('(u)'), Gio.DBusCallFlags.NONE, 2000, None,
        )
        owner2.call_sync(
            'org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
            'RequestName', GLib.Variant('(su)', (BUS_NAME, 0)),
            GLib.VariantType('(u)'), Gio.DBusCallFlags.NONE, 2000, None,
        )
        async with asyncio.timeout(2):
            while daemon.sleep_guard.owner != owner2.get_unique_name():
                await asyncio.sleep(0.01)

        # 7. Ex-owner1 sends PrepareForSleep(false) -> must be ignored
        owner1.emit_signal(None, LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE, 'PrepareForSleep', GLib.Variant('(b)', (False,)))
        owner1.emit_signal(monitor.unique_name, LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE, 'PrepareForSleep', GLib.Variant('(b)', (False,)))
        owner1.flush_sync(None)
        await asyncio.sleep(0.15)
        assert daemon.suspended

        # 8. New owner2 sends PrepareForSleep(false) -> must resume
        owner2.emit_signal(None, LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE, 'PrepareForSleep', GLib.Variant('(b)', (False,)))
        owner2.flush_sync(None)
        async with asyncio.timeout(2):
            while daemon.suspended:
                await asyncio.sleep(0.01)
        assert not daemon.suspended

        # Readiness is revoked when no authenticated owner remains.
        owner2.call_sync(
            'org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
            'ReleaseName', GLib.Variant('(s)', (BUS_NAME,)),
            GLib.VariantType('(u)'), Gio.DBusCallFlags.NONE, 2000, None,
        )
        async with asyncio.timeout(2):
            while daemon.sleep_guard.owner is not None:
                await asyncio.sleep(0.01)
        assert not daemon.sleep_monitor_ready
    finally:
        await monitor.close()
        try:
            await asyncio.wait_for(task, 2)
        except RuntimeError as err:
            assert 'Suspend monitor disconnected' in str(err)
        else:
            raise AssertionError('Expected RuntimeError on monitor close')
        for conn in (owner1, owner2, spoofer):
            conn.close_sync(None)
    assert not daemon.sleep_monitor_ready
    assert not daemon.requested

asyncio.run(main())
'''
    env = {**os.environ, 'PYTHONPATH': str(os.path.abspath('src'))}
    result = subprocess.run(
        ['dbus-run-session', '--', sys.executable, '-c', program, str(tmp_path)],
        env=env, capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
