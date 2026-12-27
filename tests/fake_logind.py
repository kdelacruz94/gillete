"""A private message bus with a stand-in logind on it, for the system-bus monitors."""

from contextlib import contextmanager
import os
import subprocess

import gi
gi.require_version('Gio', '2.0')
gi.require_version('GLib', '2.0')
from gi.repository import Gio, GLib

MANAGER = 'org.freedesktop.login1.Manager'
SESSION = 'org.freedesktop.login1.Session'
PROPERTIES = 'org.freedesktop.DBus.Properties'


@contextmanager
def private_bus(directory):
    """Yields the address of a bus only this test knows."""
    config = directory / 'bus.conf'
    config.write_text(f'''<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig><listen>unix:path={directory}/bus</listen><auth>EXTERNAL</auth>
<policy context="default"><allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/><allow own="*"/></policy>
</busconfig>''')
    process = subprocess.Popen(['dbus-daemon', '--nofork', '--nopidfile', '--print-address=1', f'--config-file={config}'],
                               stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout is not None
        yield process.stdout.readline().strip()
    finally:
        process.terminate()
        process.communicate(timeout=15)


def connect(address):
    flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
    connection = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
    connection.set_exit_on_close(False)
    return connection


class Logind:
    """Answers GetSession, Inhibit and the properties, and announces changes and suspends."""

    def __init__(self, address, path='/org/freedesktop/login1/session/_33'):
        self.path, self.active, self.preparing = path, True, False
        self.calls = []
        self.delays = []  # The reading end of each sleep lock: at end of file once it is given back.
        self.connection = connect(address)
        self.connection.add_filter(self.answer, None)
        self.connection.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus', 'RequestName',
                                  GLib.Variant('(su)', ('org.freedesktop.login1', 0)), None,
                                  Gio.DBusCallFlags.NONE, 2000, None)

    def answer(self, connection, message, incoming, _data):
        if not incoming or message.get_message_type() != Gio.DBusMessageType.METHOD_CALL:
            return message
        arguments = message.get_body().unpack()
        self.calls.append((message.get_path(), message.get_member(), arguments))
        reply = message.new_method_reply()
        if message.get_member() == 'Inhibit':
            reading, writing = os.pipe()
            self.delays.append(reading)
            reply.set_unix_fd_list(Gio.UnixFDList.new_from_array([writing]))
            body = GLib.Variant('(h)', (0,))
        elif arguments == (MANAGER, 'PreparingForSleep'):
            body = GLib.Variant('(v)', (GLib.Variant('b', self.preparing),))
        elif message.get_member() == 'GetSession':
            body = GLib.Variant('(o)', (self.path,))
        elif arguments == (SESSION, 'Id'):
            body = GLib.Variant('(v)', (GLib.Variant('s', '3'),))
        else:
            body = GLib.Variant('(v)', (self.active_value(),))
        reply.set_body(body)
        connection.send_message(reply, Gio.DBusSendMessageFlags.NONE)
        return None

    def active_value(self):
        return GLib.Variant('b', self.active) if isinstance(self.active, bool) else GLib.Variant('s', self.active)

    def announce(self, active=None):
        if active is not None:
            self.active = active
        self.connection.emit_signal(None, self.path, PROPERTIES, 'PropertiesChanged',
                                    GLib.Variant('(sa{sv}as)', (SESSION, {'Active': self.active_value()}, [])))
        self.connection.flush_sync(None)

    def prepare_for_sleep(self, starting):
        self.connection.emit_signal(None, '/org/freedesktop/login1', MANAGER, 'PrepareForSleep',
                                    GLib.Variant('(b)', (starting,)))
        self.connection.flush_sync(None)

    def close(self):
        for reading in self.delays:
            os.close(reading)
        self.connection.close_sync(None)
