"""Plain lines saying what Gillete is doing with each mouse now, and why."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import NamedTuple

from .profiles import Window

TRANSPORT = {'2.4 GHz': '2.4 GHz receiver', 'USB wired': 'USB-C cable'}
NOT_CONNECTED = 'Not connected'
CONNECT_HINT = 'Check that the receiver is plugged in and the switch underneath is on 2.4 GHz.'


class MouseState(NamedTuple):
    """What Gillete does with one mouse: level is active, paused, off or error."""
    level: str
    headline: str
    detail: str


def route(status, model):
    """The route (product, usb_path, transport) of the mouse's running session, if any."""
    state = ((status or {}).get('devices') or {}).get(model) or {}
    value = state.get('transport')
    return value if isinstance(value, dict) else None


def connection(status, model, discovered) -> str:
    """How the mouse is connected: the session's route if it has one, else the discovered devices."""
    current = route(status, model)
    if current is not None:
        transport = str(current.get('transport') or '')
    else:
        devices = [device for device in discovered if device.model == model]
        if not devices:
            return NOT_CONNECTED
        transport = devices[0].transport
    return TRANSPORT.get(transport, transport)


def retrying(state) -> str:
    if state.get('retry_on_input'):
        return ' (reconnects when you move the mouse)'
    milliseconds = state.get('retry_in_ms') or 0
    return f' (retrying in {(milliseconds + 999) // 1000} s)' if milliseconds > 0 else ''


def without_countdown(text) -> str:
    """The text without the seconds of retrying(), which change while it says the same."""
    return re.sub(r' \(retrying in \d+ s\)', '', text)


def mouse_state(status, model, discovered=(), trouble='') -> MouseState:
    """One honest summary of a mouse for the tab, banner, Status card, top bar and tray.

    Gillete is named as the mouse's owner only while its session is active. `trouble` is why a service
    that does run gives no status.
    """
    if status is None and trouble:
        return MouseState('error', 'Background service can’t be used', trouble)
    if status is None:
        return MouseState('off', 'Background service isn’t running', 'Start it in Settings to remap this mouse.')
    state = status['devices'][model]
    problem = status.get('configuration_error') or ''
    error = state.get('error') or ''
    unplugged = connection(status, model, discovered) == NOT_CONNECTED
    if state.get('active'):
        if missing := status.get('emergency_error'):
            return MouseState('error', 'Buttons are on hold: ' + missing,
                              'The emergency shortcut is not bound. Clicks wait until it is, or until Gillete '
                              'gives this mouse back.')
        if problem:
            return MouseState('error', 'Profile file problem: ' + problem,
                              'Gillete keeps remapping this mouse with the profiles it loaded before.')
        failed = state.get('action_error') or ''
        if state.get('waking'):
            return MouseState('active', 'Remapped by Gillete', 'Waking up: buttons are mapped again as soon '
                                                               'as the mouse answers; the pointer already moves.')
        if state.get('sleeping'):
            return MouseState('active', 'Remapped by Gillete', 'Asleep: wakes as soon as you use it.')
        return MouseState('active', 'Remapped by Gillete', 'Last action failed: ' + failed if failed else '')
    if problem:
        return MouseState('error', 'Stopped: ' + problem, 'Gillete can’t use the profile file until it is fixed.')
    if error and state.get('requested'):
        return MouseState('error', 'Not working: ' + error + retrying(state),
                          f'{NOT_CONNECTED}. {CONNECT_HINT}' if unplugged else '')
    if error:
        return MouseState('error', 'Stopped: ' + error, 'Enable software control again once the problem is fixed.')
    if state.get('requested'):
        return MouseState('paused', 'Waiting for this mouse',
                          f'{NOT_CONNECTED}. {CONNECT_HINT}' if unplugged else 'Gillete starts remapping it as soon as it is ready.')
    if model in status.get('startup_pending', []):
        return MouseState('paused', 'Waiting for the desktop', 'Gillete starts this mouse once the desktop is ready.')
    return MouseState('off', 'Gillete isn’t controlling this mouse', 'Enable software control on the Status tab to remap it.')


@dataclass(frozen=True)
class ActiveLine:
    text: str
    link: str | None      # 'pin', 'unpin' or None
    active: str | None    # the profile the service runs on this mouse now


def focused(status) -> Window:
    focus = (status or {}).get('focus') or {}
    return Window(**{name: str(focus.get(name) or '') for name in ('address', 'app_class', 'title', 'executable')})


def reason(config, model, state, window) -> tuple[str, str]:
    """(long, short) reason the service runs its profile on this mouse."""
    if state.get('mode') == 'pinned':
        return 'pinned to this mouse', 'pinned'
    decision = config.decision(model, window, automatic=True)
    if decision.profile_id != state.get('profile'):
        return 'chosen by the background service', 'chosen by the service'
    if decision.source == 'rule':
        rule = config.rules[decision.rule_index]
        text = (f'window title matches {rule.title}' if rule.title else
                f'app is {rule.app_class}' if rule.app_class else f'program is {rule.executable}')
        return text, text
    if not window.address:
        return 'no window is focused', 'no window focused'
    seen = window.app_class or window.title or window.executable or 'this window'
    return f'no window rule matches {seen}', f'no rule matches {seen}'


def active_line(config, model, picked, status) -> ActiveLine:
    state = status['devices'][model] if status is not None else {}
    if not state.get('active'):
        text = ('Background service isn’t reachable' if status is None else
                'Not active now · ' + mouse_state(status, model).headline)
        # A pin is saved all the same, and used once the mouse is.
        pinned = config.pinned.get(model)
        return ActiveLine(text, 'pin' if picked not in (None, pinned) else 'unpin' if pinned else None, None)
    active = state.get('profile')
    why, short = reason(config, model, state, focused(status))
    link = 'unpin' if active == picked and state.get('mode') == 'pinned' else 'pin'
    if active == picked:
        return ActiveLine('Active now · ' + why, link, active)
    name = config.profiles[active].name if active in config.profiles else active
    return ActiveLine(f'In use · {name} ({short})', link, active)
