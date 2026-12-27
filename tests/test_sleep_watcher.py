"""Hardening tests for the authenticated logind PrepareForSleep watcher."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from gillete.model import MODELS
from gillete.profiles import ProfileStore
from gillete.service import Daemon
from gillete.system_bus import ClosedEvent
from gillete.sleep_watcher import (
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
    SleepSignalGuard,
)
from service_helpers import until
from session_helpers import FakeSession, FakeSleepMonitor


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
        daemon.supervisor.requested.add(model)
        stop = asyncio.Event()
        daemon.supervisor.sessions[model] = FakeSession(stop_requested=stop)
        daemon.supervisor.snapshots[model] = SimpleNamespace(id='snap')
        daemon.supervisor.retries[model].at = 9999.0
        daemon.supervisor.retries[model].count = 5
        releases = 0

        async def record_release(label):
            nonlocal releases
            releases += 1
            return []

        daemon.supervisor.release_engines = record_release

        monitor = FakeSleepMonitor()
        queue = monitor.queue
        daemon.sleep.factory = lambda: monitor
        task = asyncio.create_task(daemon.sleep.run())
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

            async with asyncio.timeout(15):
                while daemon.sleep.guard.rejected < 6:
                    await asyncio.sleep(0.005)

            assert daemon.sleep.ready
            assert not daemon.sleep.suspended
            assert not stop.is_set()
            assert releases == 0
            assert model in daemon.supervisor.snapshots
            assert daemon.supervisor.retries[model].at == 9999.0
            assert daemon.supervisor.retries[model].count == 5

            # Now a genuine suspend followed by duplicate suspend
            queue.put_nowait(PrepareForSleepEvent(
                sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
                member=PREPARE_FOR_SLEEP, params=(True,),
            ))
            queue.put_nowait(PrepareForSleepEvent(
                sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
                member=PREPARE_FOR_SLEEP, params=(True,),
            ))
            await asyncio.wait_for(stop.wait(), 15)
            async with asyncio.timeout(15):
                while daemon.sleep.guard.rejected < 7:
                    await asyncio.sleep(0.005)
            assert daemon.sleep.suspended
            assert releases == 1
            assert not daemon.supervisor.snapshots

            # Ownership transfer on logind restart, old owner wake rejected, new owner wake accepted
            monitor.preparing = True  # The new one is about to suspend as well.
            queue.put_nowait(NameOwnerChangedEvent(
                sender=DBUS_BUS_NAME, path=DBUS_PATH, interface=DBUS_INTERFACE,
                member=NAME_OWNER_CHANGED, params=(LOGIN1_BUS_NAME, ':1.7', ':1.8'),
            ))
            queue.put_nowait(PrepareForSleepEvent(
                sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
                member=PREPARE_FOR_SLEEP, params=(False,),
            ))
            async with asyncio.timeout(15):
                while daemon.sleep.guard.rejected < 8:
                    await asyncio.sleep(0.005)
            assert daemon.sleep.suspended

            queue.put_nowait(PrepareForSleepEvent(
                sender=':1.8', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
                member=PREPARE_FOR_SLEEP, params=(False,),
            ))
            async with asyncio.timeout(15):
                while daemon.sleep.suspended:
                    await asyncio.sleep(0.005)
            assert daemon.supervisor.retries[model].at == 0
            assert daemon.supervisor.retries[model].count == 0
        finally:
            queue.put_nowait(ClosedEvent())
            with pytest.raises(RuntimeError, match='Suspend monitor disconnected'):
                await task
        assert monitor.closed
        assert not daemon.sleep.ready
        assert not daemon.supervisor.requested

    asyncio.run(check())


def test_daemon_watch_sleep_honors_initial_preparing_for_sleep_state(tmp_path):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        model = MODELS[0]
        daemon.supervisor.requested.add(model)
        stop = asyncio.Event()
        daemon.supervisor.sessions[model] = FakeSession(stop_requested=stop)
        monitor = FakeSleepMonitor()
        queue = monitor.queue
        daemon.sleep.factory = lambda: monitor
        task = asyncio.create_task(daemon.sleep.run())
        try:
            queue.put_nowait(ReadyEvent(owner=':1.7', suspended=True))
            await asyncio.wait_for(stop.wait(), 15)
            assert daemon.sleep.ready and daemon.sleep.suspended
            queue.put_nowait(PrepareForSleepEvent(
                sender=':1.7', path=LOGIN1_PATH, interface=LOGIN1_MANAGER_INTERFACE,
                member=PREPARE_FOR_SLEEP, params=(False,),
            ))
            async with asyncio.timeout(15):
                while daemon.sleep.suspended:
                    await asyncio.sleep(0.005)
            assert not daemon.sleep.suspended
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
        if method == 'Get' and path == LOGIN1_PATH and destination == owner2.get_unique_name():
            return GLib.Variant('(v)', (GLib.Variant('b', True),))  # The second owner is about to suspend as well.
        return original_call(conn, destination, path, interface, method, *args)

    Gio.DBusConnection.call_sync = call_with_transfer
    daemon = Daemon(ProfileStore(root / 'profiles.json'))
    model = MODELS[0]
    daemon.supervisor.requested.add(model)
    stop = asyncio.Event()
    daemon.supervisor.sessions[model] = SimpleNamespace(stop_requested=stop)
    monitor = GioSleepMonitor(bus_address=addr, bus_name=BUS_NAME)
    daemon.sleep.factory = lambda: monitor

    task = asyncio.create_task(daemon.sleep.run())
    try:
        async with asyncio.timeout(15):
            while not daemon.sleep.ready:
                await asyncio.sleep(0.01)
        assert daemon.sleep.guard.owner == owner1.get_unique_name()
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
        assert not daemon.sleep.suspended
        assert not stop.is_set()
        assert daemon.sleep.guard.owner == owner1.get_unique_name()

        # Gio's high-level callbacks omit the destination and unpack nested variants.
        # Even the genuine owner must send a broadcast with exactly signature b.
        owner1.emit_signal(monitor.unique_name, LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE,
                           'PrepareForSleep', GLib.Variant('(b)', (True,)))
        owner1.emit_signal(None, LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE,
                           'PrepareForSleep', GLib.Variant('(v)', (GLib.Variant('b', True),)))
        # A real, redundant wake acts as an ordered barrier on the same connection.
        rejected = daemon.sleep.guard.rejected
        owner1.emit_signal(None, LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE,
                           'PrepareForSleep', GLib.Variant('(b)', (False,)))
        owner1.flush_sync(None)
        async with asyncio.timeout(15):
            while daemon.sleep.guard.rejected == rejected and not stop.is_set():
                await asyncio.sleep(0.01)
        assert not stop.is_set() and not daemon.sleep.suspended

        # 5. Real owner1 sends PrepareForSleep(true) -> must suspend
        owner1.emit_signal(None, LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE, 'PrepareForSleep', GLib.Variant('(b)', (True,)))
        owner1.flush_sync(None)
        await asyncio.wait_for(stop.wait(), 15)
        assert daemon.sleep.suspended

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
        async with asyncio.timeout(15):
            while daemon.sleep.guard.owner != owner2.get_unique_name():
                await asyncio.sleep(0.01)

        # 7. Ex-owner1 sends PrepareForSleep(false) -> must be ignored
        owner1.emit_signal(None, LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE, 'PrepareForSleep', GLib.Variant('(b)', (False,)))
        owner1.emit_signal(monitor.unique_name, LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE, 'PrepareForSleep', GLib.Variant('(b)', (False,)))
        owner1.flush_sync(None)
        await asyncio.sleep(0.15)
        assert daemon.sleep.suspended

        # 8. New owner2 sends PrepareForSleep(false) -> must resume
        owner2.emit_signal(None, LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE, 'PrepareForSleep', GLib.Variant('(b)', (False,)))
        owner2.flush_sync(None)
        async with asyncio.timeout(15):
            while daemon.sleep.suspended:
                await asyncio.sleep(0.01)
        assert not daemon.sleep.suspended

        # Readiness is revoked when no authenticated owner remains.
        owner2.call_sync(
            'org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
            'ReleaseName', GLib.Variant('(s)', (BUS_NAME,)),
            GLib.VariantType('(u)'), Gio.DBusCallFlags.NONE, 2000, None,
        )
        async with asyncio.timeout(15):
            while daemon.sleep.guard.owner is not None:
                await asyncio.sleep(0.01)
        assert not daemon.sleep.ready
    finally:
        await monitor.close()
        try:
            await asyncio.wait_for(task, 15)
        except RuntimeError as err:
            assert 'Suspend monitor disconnected' in str(err)
        else:
            raise AssertionError('Expected RuntimeError on monitor close')
        for conn in (owner1, owner2, spoofer):
            conn.close_sync(None)
    assert not daemon.sleep.ready
    assert not daemon.supervisor.requested

asyncio.run(main())
'''
    result = subprocess.run(
        ['dbus-run-session', '--', sys.executable, '-c', program, str(tmp_path)],
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout


# ---- The sleep lock: logind waits while the mice go back to normal mode ----------------------

def given_back(reading):
    """Whether the holder closed its end of the lock."""
    os.set_blocking(reading, False)
    try:
        return os.read(reading, 1) == b''
    except BlockingIOError:
        return False


def test_a_suspend_waits_for_the_mice_on_a_real_bus_and_the_next_one_does_too(tmp_path):
    from fake_logind import Logind, private_bus
    from gillete.desktop_session import SleepWatch
    from gillete.sleep_watcher import GioSleepMonitor

    async def check(address, logind):
        released, resumed = asyncio.Event(), []

        async def on_suspend():
            await released.wait()
        watch = SleepWatch(on_suspend, lambda: resumed.append(1), lambda: None)
        watch.factory = lambda: GioSleepMonitor(bus_address=address)
        task = asyncio.create_task(watch.run())
        try:
            await until(lambda: watch.delay is not None)
            assert ('/org/freedesktop/login1', 'Inhibit',
                    ('sleep', 'Gillete', 'Return the mice to normal mode', 'delay')) in logind.calls
            first, = logind.delays
            logind.prepare_for_sleep(True)
            await until(lambda: watch.suspended)
            await asyncio.sleep(.05)
            assert not given_back(first)  # The mice are still being released.
            released.set()
            await until(lambda: given_back(first))
            logind.prepare_for_sleep(False)
            await until(lambda: len(logind.delays) == 2 and watch.delay is not None)
            assert resumed == [1] and not given_back(logind.delays[1])
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert given_back(logind.delays[1])  # A stopping service never leaves a lock behind.
    with private_bus(tmp_path) as address:
        logind = Logind(address)
        try:
            asyncio.run(check(address, logind))
        finally:
            logind.close()


def test_a_logind_that_was_restarted_is_asked_for_the_lock_again(tmp_path):
    from fake_logind import Logind, private_bus
    from gillete.desktop_session import SleepWatch
    from gillete.sleep_watcher import GioSleepMonitor

    async def check(address, first):
        async def on_suspend():
            pass
        watch = SleepWatch(on_suspend, lambda: None, lambda: None)
        watch.factory = lambda: GioSleepMonitor(bus_address=address)
        task = asyncio.create_task(watch.run())
        second = None
        try:
            await until(lambda: watch.delay is not None)
            first.close()
            await until(lambda: not watch.ready)
            second = Logind(address)
            await until(lambda: watch.ready and second.delays)
            assert not given_back(second.delays[0])
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if second is not None:
                second.close()
    with private_bus(tmp_path) as address:
        asyncio.run(check(address, Logind(address)))


def owner_change(old, new):
    return NameOwnerChangedEvent(DBUS_BUS_NAME, DBUS_PATH, DBUS_INTERFACE, NAME_OWNER_CHANGED, (LOGIN1_BUS_NAME, old, new))


def sleep_signal(owner, starting):
    return PrepareForSleepEvent(owner, LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE, PREPARE_FOR_SLEEP, (starting,))


@pytest.mark.parametrize('asleep, still_preparing', [(True, False), (True, True), (False, True), (False, False)])
def test_a_logind_that_was_restarted_is_asked_whether_the_computer_sleeps(tmp_path, asleep, still_preparing):
    """The new one says nothing about a sleep that began before it: the mice were left alone until the next one."""
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        model, monitor = MODELS[0], FakeSleepMonitor()
        daemon.supervisor.requested.add(model)
        daemon.sleep.factory = lambda: monitor
        task = asyncio.create_task(daemon.sleep.run())
        try:
            monitor.queue.put_nowait(ReadyEvent(owner=':1.7'))
            if asleep:
                monitor.queue.put_nowait(sleep_signal(':1.7', True))
            await until(lambda: daemon.sleep.ready and daemon.sleep.suspended is asleep)
            daemon.supervisor.retries[model].at = 9999.0
            monitor.preparing = still_preparing
            monitor.queue.put_nowait(owner_change(':1.7', ''))
            await until(lambda: not daemon.sleep.ready)
            assert daemon.sleep.suspended is asleep and not monitor.asked  # Nobody there to ask.
            locks = len(monitor.delays)
            monitor.queue.put_nowait(owner_change('', ':1.8'))
            await until(lambda: monitor.asked == [':1.8'] and daemon.sleep.suspended is still_preparing)
            await until(lambda: still_preparing or len(monitor.delays) > locks and daemon.sleep.delay is not None)
            assert daemon.sleep.ready
            assert (daemon.supervisor.retries[model].at == 0) is (asleep and not still_preparing)  # Taken back at once.
            # From here on its own announcements count again, in the state it is in.
            for starting in ([False, True] if still_preparing else [True, False]):
                monitor.queue.put_nowait(sleep_signal(':1.8', starting))
                await until(lambda expected=starting: daemon.sleep.suspended is expected)
        finally:
            monitor.queue.put_nowait(ClosedEvent())
            with pytest.raises(RuntimeError, match='Suspend monitor disconnected'):
                await task
    asyncio.run(check())


@pytest.mark.parametrize('answer, sleeping', [(True, True), (False, False), ('yes', False), (None, False)])
def test_a_logind_that_does_not_say_that_the_computer_sleeps_counts_as_awake(monkeypatch, answer, sleeping):
    """Otherwise the mice would be left alone until the next sleep. None is no answer, or a refusal."""
    from gillete.sleep_watcher import GioSleepMonitor
    GLib = pytest.importorskip('gi.repository.GLib')
    monitor, asked = GioSleepMonitor(), []

    def call(destination, *_arguments):
        asked.append(destination)
        if answer is None:
            raise GLib.Error('Timeout was reached')
        return (answer,)
    monkeypatch.setattr(monitor, 'call', call)
    assert monitor.preparing_for_sleep(':1.8') is sleeping and asked == [':1.8']


def test_a_sleep_that_ended_while_logind_was_away_ends_on_a_real_bus(tmp_path):
    from fake_logind import Logind, private_bus
    from gillete.desktop_session import SleepWatch
    from gillete.sleep_watcher import GioSleepMonitor

    async def check(address, first):
        resumed = []

        async def on_suspend():
            pass
        watch = SleepWatch(on_suspend, lambda: resumed.append(1), lambda: None)
        watch.factory = lambda: GioSleepMonitor(bus_address=address)
        task = asyncio.create_task(watch.run())
        second = None
        try:
            await until(lambda: watch.delay is not None)
            first.prepare_for_sleep(True)
            await until(lambda: watch.suspended)
            first.close()
            await until(lambda: not watch.ready)
            second = Logind(address)
            await until(lambda: watch.delay is not None)
            assert resumed == [1] and watch.ready and not watch.suspended and second.delays
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if second is not None:
                second.close()
    with private_bus(tmp_path) as address:
        asyncio.run(check(address, Logind(address)))


def test_without_the_lock_suspend_still_releases_the_mice(caplog):
    from gillete.desktop_session import SleepWatch

    async def check():
        released = []

        async def on_suspend():
            released.append(1)
        watch, monitor = SleepWatch(on_suspend, lambda: None, lambda: None), FakeSleepMonitor()

        def refused():
            raise OSError('Permission denied')
        monitor.delay_sleep = refused
        watch.factory = lambda: monitor
        task = asyncio.create_task(watch.run())
        monitor.queue.put_nowait(ReadyEvent(owner=':1.7'))
        monitor.queue.put_nowait(PrepareForSleepEvent(':1.7', LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE, PREPARE_FOR_SLEEP, (True,)))
        await until(lambda: released)
        monitor.queue.put_nowait(ClosedEvent())
        with pytest.raises(RuntimeError):
            await task
    asyncio.run(check())
    assert 'A suspend will not wait for the mice to be released: Permission denied' in caplog.text


def test_a_lock_that_arrives_after_the_service_stopped_is_given_back():
    from gillete.desktop_session import SleepWatch

    async def check():
        async def on_suspend():
            pass
        watch, monitor = SleepWatch(on_suspend, lambda: None, lambda: None), FakeSleepMonitor()
        answer, asked, give = threading.Event(), threading.Event(), monitor.delay_sleep

        def slowly():
            asked.set()
            assert answer.wait(15)
            return give()
        monitor.delay_sleep, watch.factory = slowly, lambda: monitor
        task = asyncio.create_task(watch.run())
        monitor.queue.put_nowait(ReadyEvent(owner=':1.7'))
        await until(asked.is_set)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        answer.set()
        await until(lambda: monitor.delays)
        await asyncio.get_running_loop().shutdown_default_executor()
        assert watch.delay is None
        with pytest.raises(OSError, match='Bad file descriptor'):
            os.fstat(monitor.delays[0])
    asyncio.run(check())


@pytest.mark.parametrize('finishes', [True, False])
def test_the_wait_ends_with_the_last_mouse_or_after_the_limit(tmp_path, monkeypatch, caplog, finishes):
    monkeypatch.setattr('gillete.service.SUSPEND_SECONDS', 15 if finishes else .05)

    async def check():
        daemon, order = Daemon(ProfileStore(tmp_path / 'profiles.json')), []
        session, restored = FakeSession(), asyncio.Event()

        async def run():
            await session.stop_requested.wait()
            await restored.wait()
            order.append('mouse released')
        task = asyncio.create_task(run())
        daemon.supervisor.sessions[MODELS[0]], daemon.supervisor.tasks[MODELS[0]] = session, task
        suspend = asyncio.create_task(daemon.suspended())
        suspend.add_done_callback(lambda _: order.append('sleep allowed'))
        await session.stop_requested.wait()
        if finishes:
            restored.set()
        await suspend
        await asyncio.sleep(0)
        assert order == (['mouse released', 'sleep allowed'] if finishes else ['sleep allowed'])
        restored.set()
        await task
    asyncio.run(check())
    assert ('1 of 1 mice were not released within' in caplog.text) is not finishes
