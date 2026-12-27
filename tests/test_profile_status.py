from gillete.devices import Device
from gillete.model import MODELS
from gillete.profile_status import MouseState, connection, mouse_state

V2, V3 = MODELS
ROUTE = {'product': 0xB4, 'usb_path': '/sys/devices/test/usb1/1-4', 'transport': '2.4 GHz'}


def status(**device):
    """A daemon status shaped like Daemon.status(), with one mouse described."""
    base = {'requested': False, 'active': False, 'profile': None, 'error': '', 'transport': None,
            'retry_in_ms': 0, 'action_error': '', 'mode': 'automatic'}
    return {'running': True, 'configuration_error': '', 'startup_pending': [],
            'devices': {V2: {**base, **device}, V3: dict(base)}}


def wired(model=V2):
    return Device(model, 'Test mouse', 'USB wired', 0xB5, '/sys/devices/test/usb1/1-2', '')


def test_active_mouse_with_a_real_shaped_route_uses_that_route():
    state = status(requested=True, active=True, profile='default', transport=ROUTE)
    assert mouse_state(state, V2, [wired()]) == MouseState('active', 'Remapped by Gillete', '')
    assert connection(state, V2, [wired()]) == '2.4 GHz receiver'
    assert connection(state, V2, []) == '2.4 GHz receiver'


def test_requested_mouse_with_an_error_and_a_retry_says_not_working():
    state = status(requested=True, error='Device timeout', retry_in_ms=2500)
    level, headline, _detail = mouse_state(state, V2, [wired()])
    assert level == 'error' and headline == 'Not working: Device timeout (retrying in 3 s)'
    assert 'Gillete' not in headline


def test_another_application_owning_the_mouse_is_an_error_not_gillete():
    error = 'Another application owns a mouse interface; suspend its remapping first'
    level, headline, detail = mouse_state(status(requested=True, error=error, retry_in_ms=4000), V2, [wired()])
    assert level == 'error' and headline.startswith('Not working: Another application owns a mouse interface')
    assert 'retrying in 4 s' in headline and 'Gillete' not in headline + detail


def test_unrequested_mouse_is_off_and_a_dropped_one_says_stopped():
    assert mouse_state(status(), V2, [wired()]).level == 'off'
    assert 'isn’t controlling' in mouse_state(status(), V2, [wired()]).headline
    stopped = mouse_state(status(error='Unsupported firmware'), V2, [wired()])
    assert stopped.level == 'error' and stopped.headline == 'Stopped: Unsupported firmware'


def test_requested_but_waiting_mouse_is_paused_and_says_when_it_is_not_connected():
    waiting = mouse_state(status(requested=True), V2, [])
    assert waiting.level == 'paused' and 'Not connected' in waiting.detail
    assert 'Not connected' not in mouse_state(status(requested=True), V2, [wired()]).detail


def test_configuration_error_is_reported_for_every_mouse():
    state = status(requested=False)
    state['configuration_error'] = 'Invalid configuration fields'
    for model in MODELS:
        level, headline, _detail = mouse_state(state, model, [])
        assert level == 'error' and 'Invalid configuration fields' in headline
    running = status(requested=True, active=True, profile='default', transport=ROUTE)
    running['configuration_error'] = 'Latest profile change was not applied: bad file'
    level, headline, detail = mouse_state(running, V2, [])
    assert level == 'error' and 'Latest profile change was not applied' in headline and 'keeps remapping' in detail


def test_buttons_that_wait_for_the_stop_shortcut_are_an_error():
    running = status(requested=True, active=True, profile='default', transport=ROUTE)
    running['emergency_error'] = 'Hyprland did not answer in time'
    level, headline, detail = mouse_state(running, V2, [])
    assert level == 'error' and headline == 'Buttons are on hold: Hyprland did not answer in time'
    assert 'emergency shortcut is not bound' in detail
    assert mouse_state(running, V3, []).level == 'off'  # Nothing of it is on hold.


def test_unreachable_service_is_off_and_discovered_devices_name_the_connection():
    assert mouse_state(None, V2, []) == ('off', 'Background service isn’t running', 'Start it in Settings to remap this mouse.')
    # One that runs but gives no status is something else: there is nothing to start.
    assert mouse_state(None, V2, [], 'It uses other profiles') == ('error', 'Background service can’t be used', 'It uses other profiles')
    assert connection(None, V2, []) == 'Not connected'
    assert connection(None, V2, [wired()]) == 'USB-C cable'
    assert connection(None, V3, [wired()]) == 'Not connected'
