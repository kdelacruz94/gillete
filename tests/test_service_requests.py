"""What the service refuses: every request comes from a socket, so each field is checked before it acts."""
import asyncio
import json
import os
import socket
from types import SimpleNamespace

import pytest

from gillete import control_client
from gillete.control_server import ControlServer, HoldFeed
from gillete.device_session import DeviceSession
from gillete.model import MODELS, Profile
from gillete.power_controls import PowerDraft
from gillete.profiles import Configuration, ProfileStore
from gillete.protocol import DeviceUnavailable, RecoveryRequired
from gillete.service import Daemon
from gillete.session_errors import ChangeSaved
from session_helpers import FakeSession, idle_mouse

V2, V3 = MODELS


async def refused(_data):
    raise AssertionError('Nobody asks this server for anything')


def server(authorize=lambda _peer: None, command=refused, feed=None):
    return ControlServer(authorize, command, feed or HoldFeed(list, asyncio.Event()))


class Session(FakeSession):
    """A connected mouse that records what would be written to it."""

    def __init__(self, model):
        super().__init__(idle_mouse(model), ready=True)
        self.written, self.polled, self.outcome = [], 0, 'applied'

    async def read_power(self):
        return {'idle_sleep_seconds': 300}

    async def apply_power(self, draft, *, polling=None):
        self.written.append((draft, polling))
        return {'status': self.outcome}

    async def read_extras(self):
        return {'smart_tracking': True}

    async def apply_extras(self, draft):
        self.written.append(draft)
        return {'status': self.outcome}

    async def apply_settings(self, reviewed, draft):
        self.written.append((reviewed, draft))

    def notify_polling_change(self):
        self.polled += 1


@pytest.fixture
def service(tmp_path):
    store = ProfileStore(tmp_path / 'profiles.json')
    store.save(Configuration(profiles={'default': Profile('default', 'Default'), 'game': Profile('game', 'Game')}),
               expected_revision=0)
    daemon = Daemon(store)
    daemon.supervisor.sessions = {model: Session(model) for model in MODELS}

    def ask(command, model=None, **settings):
        return asyncio.run(daemon.command({'command': command, 'model': model, 'settings': settings}))
    return SimpleNamespace(daemon=daemon, ask=ask, sessions=daemon.supervisor.sessions,
                           saved=lambda: json.loads((tmp_path / 'devices.json').read_text()))


@pytest.mark.parametrize('command, model, settings, message', [
    ('format-disk', V2, {}, 'Unknown service command'),
    (['status'], V2, {}, 'Invalid service request'),
    ('power-read', None, {}, 'Unknown mouse model'),
    ('power-read', 'Mouse', {}, 'Unknown mouse model'),
    ('settings-apply', V3, {'reviewed': {}, 'draft': {'stages': 5}}, 'Invalid DPI stages'),
    ('settings-apply', V3, {'reviewed': {}, 'draft': {'stages': [5]}}, 'Invalid DPI pair'),
    ('power-apply', V3, {'color_of_the_day': 1}, 'Invalid power settings field'),
    ('power-apply', V3, {'preset': 'max-power'}, 'Unknown power preset'),
    ('power-apply', V3, {'polling': 8000}, 'Polling rate must be'),
    ('power-apply', V3, {'polling': True}, 'Polling rate must be'),
    ('extras-apply', V3, {'idle_sleep_seconds': 300}, 'Invalid scroll or sensor settings field'),
    ('polling-profile', V3, {'profile': 'nobody', 'polling': 500}, 'Unknown profile'),
    ('polling-profile', V3, {'profile': ['game'], 'polling': 500}, 'Unknown profile'),
    ('polling-profile', V3, {'profile': 'game', 'polling': '500'}, 'Polling rate must be'),
    ('polling-profile', V3, {'profile': 'game', 'polling': 333}, '(?i)polling'),
    ('sensitivity-profile', V3, {'profile': 'game', 'sensitivity': '50'}, 'Sensitivity must be'),
    ('sensitivity-profile', V3, {'profile': 'game', 'sensitivity': 1000}, '(?i)sensitivity'),
    ('dpi-keep', V3, {'keep': 'yes'}, 'Choose whether to keep the DPI'),
    ('notifications', None, {'enabled': 1}, 'Choose true or false'),
    ('inter-device-hypershift', None, {}, 'Choose true or false'),
    ('settings-apply', V3, {'reviewed': {}, 'draft': {'firmware': 1}}, 'Invalid settings change'),
    ('settings-apply', V3, {'reviewed': {'dpi': 5}, 'draft': {}}, 'Invalid settings change'),
    ('settings-apply', V3, {'reviewed': {}, 'draft': {'dpi': [400, '800']}}, 'Invalid DPI pair'),
    ('settings-apply', V3, {'reviewed': {}, 'draft': {'stages': [[400]]}}, 'Invalid DPI pair'),
])
def test_an_invalid_request_is_refused_before_it_reaches_a_mouse_or_a_file(service, command, model, settings, message):
    before = service.daemon.preferences.document()
    with pytest.raises(ValueError, match=message):
        service.ask(command, model, **settings)
    assert not any(session.written for session in service.sessions.values())
    assert service.daemon.preferences.document() == before


@pytest.mark.parametrize('state, message', [
    (None, 'not connected to this mouse'), ({'ready': False}, 'not connected to this mouse'), ({'sleeping': True}, 'asleep')])
@pytest.mark.parametrize('command', ['settings-read', 'settings-apply', 'power-read', 'power-apply', 'extras-read', 'extras-apply'])
def test_a_mouse_that_cannot_answer_is_named_as_the_reason(service, command, state, message):
    if state is None:
        del service.sessions[V3]
    else:
        service.sessions[V3].__dict__.update(state)
    with pytest.raises(ValueError, match=message):
        service.ask(command, V3)


def test_valid_changes_reach_the_mouse_and_only_what_was_asked(service):
    assert service.ask('power-apply', V3, low_power_percent=30, polling=500) == {
        'idle_sleep_seconds': 300, 'profile_polling': {}, 'profile_sensitivity': {}, 'outcome': 'applied'}
    (draft, polling), = service.sessions[V3].written
    assert polling == 500 and {k: v for k, v in vars(draft).items() if v is not None} == {'low_power_percent': 30}
    assert service.ask('extras-apply', V2, smart_tracking=False)['outcome'] == 'applied'
    draft, = service.sessions[V2].written
    assert {k: v for k, v in vars(draft).items() if v is not None} == {'smart_tracking': False}


def test_profile_tuning_is_saved_applied_to_the_running_mouse_and_cleared(service):
    assert service.ask('polling-profile', V3, profile='game', polling=500)['profile_polling'] == {'game': 500}
    assert service.sessions[V3].polled == 1 and service.sessions[V2].polled == 0
    assert service.ask('sensitivity-profile', V2, profile='game', sensitivity=60)['profile_sensitivity'] == {'game': 60}
    assert service.saved()['mice'][V3]['profile_polling'] == {'game': 500}
    assert service.ask('polling-profile', V3, profile='game')['profile_polling'] == {}
    assert service.ask('notifications', enabled=False) == {'notifications': False, 'warning': ''}
    assert service.ask('inter-device-hypershift', enabled=True)['inter_device_hypershift'] is True


def test_a_preference_that_cannot_be_saved_says_so_and_is_saved_with_the_next_change(service, monkeypatch):
    real, broken = service.daemon.preferences.save, [True]

    def save(*args, **options):
        if broken.pop():
            raise OSError('No space left on device')
        return real(*args, **options)
    monkeypatch.setattr(service.daemon.preferences, 'save', save)
    answer = service.ask('notifications', enabled=False)
    assert 'this session only' in answer['warning'] and 'No space left' in answer['warning']
    broken.append(False)
    # The same value again changes nothing, but the save that failed is still owed.
    assert service.ask('notifications', enabled=False)['warning'] == ''
    assert service.saved()['options'] == {'notifications': False}


def test_an_unexpected_failure_is_logged_with_its_cause_and_an_expected_one_is_not(tmp_path, caplog):
    from gillete.control_client import request
    failures = [ValueError('Unknown profile'), KeyError('dpi')]

    async def command(_data):
        raise failures.pop(0)

    async def check():
        path = tmp_path / 'control.sock'
        async with await server(command=command).start(path):
            for _ in range(2):
                with pytest.raises(RuntimeError):
                    await request('status', path=path)
    asyncio.run(check())
    record, = caplog.records
    assert record.name == 'gillete.control_server' and record.exc_info[0] is KeyError


@pytest.mark.parametrize('command, field, saved, value', [('polling-profile', 'polling', 'profile_polling', 500),
                                                          ('sensitivity-profile', 'sensitivity', 'profile_sensitivity', 50)])
def test_what_a_deleted_profile_left_behind_can_be_cleared(service, command, field, saved, value):
    preferences = service.daemon.preferences
    getattr(preferences, f'set_{saved}')(V3, 'deleted', value)
    preferences.save()
    assert service.saved()['mice'][V3][saved] == {'deleted': value}
    with pytest.raises(ValueError, match='Unknown profile'):
        service.ask(command, V3, profile='deleted', **{field: value})
    service.ask(command, V3, profile='deleted')
    assert service.saved()['mice'][V3].get(saved, {}) == {}


@pytest.mark.parametrize('outcome', ['applied', 'unchanged'])
@pytest.mark.parametrize('command, settings', [('power-apply', {'idle_sleep_seconds': 300}),
                                               ('extras-apply', {'smart_tracking': True})])
def test_a_change_that_cannot_be_read_back_is_not_called_a_failed_change(service, command, settings, outcome):
    async def silent():
        raise DeviceUnavailable('No matching completed reply; request was not resent')
    session = service.sessions[V3]
    session.outcome, session.read_power, session.read_extras = outcome, silent, silent
    with pytest.raises((OSError, ValueError)) as refused:
        service.ask(command, V3, **settings)
    assert str(refused.value).startswith('The change is saved on the mouse, but') is (outcome == 'applied')
    assert 'request was not resent' in str(refused.value)


def test_the_editor_learns_that_a_change_it_could_not_read_back_is_on_the_mouse(tmp_path):
    """The one line of the answer says it, not only the sentence for people."""
    async def check():
        failures = [ChangeSaved('The change is saved on the mouse, but reading it failed'),
                    RecoveryRequired('Settings recovery required: settings-1.json'), ValueError('Refused')]

        async def command(_data):
            raise failures.pop(0)
        path = tmp_path / 'control.sock'
        listening = await server(command=command).start(path)
        for kind, changed in ((control_client.ChangeSaved, True), (control_client.ChangeUnknown, True), (RuntimeError, False)):
            with pytest.raises(RuntimeError) as failed:
                await control_client.request('power-apply', path=path)
            assert type(failed.value) is kind and control_client.may_have_changed(failed.value) is changed
        listening.close()
        with pytest.raises(control_client.ServiceNotRunning) as absent:
            await control_client.request('power-apply', path=path)
        assert not control_client.may_have_changed(absent.value)
    asyncio.run(check())
    for lost in (TimeoutError('30 seconds'), ConnectionError('stopped before it answered'), ValueError('half an answer')):
        assert control_client.may_have_changed(lost)


def test_a_polling_rate_that_fails_after_the_power_change_says_what_was_saved(tmp_path):
    session = DeviceSession(idle_mouse(V3), None, tmp_path, None)

    def set_polling(_hz):
        raise DeviceUnavailable('No matching completed reply; request was not resent')
    session.ready = True
    session.controls = SimpleNamespace(apply_power=lambda _draft: {'status': 'applied-readback-verified'}, set_polling=set_polling)
    with pytest.raises(ValueError, match='saved on the mouse, but setting the polling rate failed'):
        asyncio.run(session.apply_power(PowerDraft(), polling=500))


def test_only_the_owner_can_open_the_control_socket(tmp_path):
    async def check():
        listening = await server().start(tmp_path / 'control.sock')
        assert (tmp_path / 'control.sock').stat().st_mode & 0o777 == 0o600
        listening.close()
        await listening.wait_closed()
    previous = os.umask(0)
    try:
        asyncio.run(check())
    finally:
        os.umask(previous)


def test_a_viewer_that_stops_reading_does_not_keep_the_service_from_ending(tmp_path, monkeypatch):
    monkeypatch.setattr('gillete.control_server.CLIENT_SECONDS', .05)

    async def check():
        shutdown, held = asyncio.Event(), []
        feed = HoldFeed(lambda: list(held), shutdown)
        listening = await server(feed=feed).start(tmp_path / 'control.sock')
        with socket.socket(socket.AF_UNIX) as viewer:
            viewer.connect(str(tmp_path / 'control.sock'))
            viewer.sendall(b'{"command": "watch-hypershift"}\n')
            async with asyncio.timeout(15):
                while not feed.watchers:
                    await asyncio.sleep(.001)
                while feed.watchers:  # Until its socket is full and the service gives up on it.
                    held[:] = [] if held else [V3]
                    feed.changed()
                    await asyncio.sleep(0)
                shutdown.set()
                listening.close()
                await listening.wait_closed()
    asyncio.run(check())


@pytest.mark.parametrize('command, profile', [('select-profile', {}), ('select-profile', 5), ('pin', None), ('pin', ['game'])])
def test_a_profile_is_chosen_by_its_name_only(service, command, profile):
    with pytest.raises(ValueError, match='Choose a profile'):
        asyncio.run(service.daemon.command({'command': command, 'model': V2, 'profile': profile}))
