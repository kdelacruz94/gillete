"""Service commands that read or change a running mouse's settings and the saved preferences."""

import asyncio
from collections.abc import Callable
from dataclasses import fields, replace
import logging

from .device_prefs import DevicePreferences
from .durable import durable_json
from .hardware_extras import ExtrasDraft, sensor_to_restore, TRACKING_STAYS, V2_PRODUCT
from .mapping_view import MODEL_NAMES
from .power_controls import PowerDraft, max_battery_preset
from .session_errors import already_saved
from .settings import DPI_MAX, POLLING, SettingsDraft, Stages, decode_dpi, decode_polling


logger = logging.getLogger(__name__)

READ_BACK = 'reading it back afterwards'


def settings_view(raw, model, product):
    """Decoded live settings for the editor: hex as read, plus plain values."""
    view = {'model': model, 'product': product, 'settings': raw, 'dpi_max': DPI_MAX[product],
            # The wired V3's setting writes are not validated yet.
            'writable': product != 0xE7}
    try:
        view['dpi'] = list(decode_dpi(bytes.fromhex(raw['dpi']), product))
        stages = Stages.decode(bytes.fromhex(raw['stages']), product)
        view['stages'] = {'active': stages.active, 'values': [list(v) for v in stages.values]}
    except (KeyError, ValueError) as error:
        raise ValueError('The mouse returned DPI values Gillete does not recognize: ' + str(error)) from error
    try:
        view['polling'] = decode_polling(bytes.fromhex(raw['polling']), product)
    except (KeyError, ValueError):
        view['polling'] = None
    return view


def dpi_stages(value) -> tuple[tuple[int, int], ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError('Invalid DPI stages')
    return tuple(map(dpi_pair, value))


def dpi_pair(value) -> tuple[int, int]:
    if not isinstance(value, (list, tuple)) or len(value) != 2 or any(type(axis) is not int for axis in value):
        raise ValueError('Invalid DPI pair')
    return value[0], value[1]


def settings_draft(draft) -> SettingsDraft:
    dpi, stages = draft.get('dpi'), draft.get('stages')
    return SettingsDraft(dpi=None if dpi is None else dpi_pair(dpi),
                         stages=None if stages is None else dpi_stages(stages),
                         active=draft.get('active'), polling=draft.get('polling'))


def draft_from(request, base, *, also=(), subject):
    """A draft from a request's fields. The dataclass is the one list of what is allowed."""
    names = {field.name for field in fields(base)}
    if set(request) - names - set(also):
        raise ValueError(f'Invalid {subject} settings field')
    return replace(base, **{name: value for name, value in request.items() if name in names})


def switch(request, subject) -> bool:
    if type(request.get('enabled')) is not bool:
        raise ValueError(f'Choose true or false for {subject}')
    return request['enabled']


class SettingsCommands:
    def __init__(self, supervisor, preferences: DevicePreferences, configuration: Callable):
        self.supervisor, self.preferences = supervisor, preferences
        # The loaded profile configuration, or ValueError without one.
        self.configuration = configuration
        self.warning = ''
        self.lock = asyncio.Lock()
        # Commands about one mouse.
        self.handlers = {
            'settings-read': self.read, 'settings-apply': self.apply, 'dpi-keep': self.keep_dpi,
            'power-read': self.read_power, 'power-apply': self.apply_power,
            'extras-read': self.read_extras, 'extras-apply': self.apply_extras,
            'polling-profile': self.set_profile_polling, 'sensitivity-profile': self.set_profile_sensitivity}
        # Commands about the service.
        self.switches = {'inter-device-hypershift': self.set_inter_device_hypershift,
                         'notifications': self.set_notifications}

    # Preferences.

    async def save(self):
        async with self.lock:
            snapshot = self.preferences.snapshot()
            try:
                await asyncio.to_thread(self.preferences.save, *snapshot, writer=durable_json)
                self.warning = ''
            except OSError as error:
                self.warning = f'DPI preferences are in effect for this session only. Could not save: {error}'
                logger.warning('%s', self.warning)

    async def save_if(self, changed):
        """An earlier save that failed is tried again with the next change."""
        if changed or self.warning:
            await self.save()

    def view(self, model):
        entry = self.preferences.entry(model)
        return {'keep_dpi': entry['keep_dpi'], 'saved_dpi': list(entry['dpi']) if entry['dpi'] else None,
                'warning': self.warning}

    async def set_inter_device_hypershift(self, request):
        enabled = switch(request, 'inter-device HyperShift')
        if not enabled and self.preferences.inter_device_hypershift():
            for session in self.supervisor.sessions.values():
                if (profile := session.needs_other_mouse()) is not None:
                    raise ValueError(
                        f'Inter-Device HyperShift is in use: “{profile.name}” has HyperShift assignments on the '
                        f'{MODEL_NAMES[session.device.model]}, but no HyperShift button there. '
                        'Assign one, or remove those assignments, first.')
        await self.save_if(self.preferences.set_inter_device_hypershift(enabled))
        return {'inter_device_hypershift': self.preferences.inter_device_hypershift(), 'warning': self.warning}

    async def set_notifications(self, request):
        await self.save_if(self.preferences.set_notifications(switch(request, 'desktop notifications')))
        return {'notifications': self.preferences.notifications(), 'warning': self.warning}

    def tuned_profile(self, request, value) -> str:
        """The profile a request sets a value for. A value left from a deleted profile can only be cleared."""
        identifier = request.get('profile')
        if not isinstance(identifier, str) or value is not None and identifier not in self.configuration().profiles:
            raise ValueError('Unknown profile')
        return identifier

    async def set_profile_polling(self, model, request):
        polling = request.get('polling')
        profile = self.tuned_profile(request, polling)
        if polling is not None and type(polling) is not int:
            raise ValueError('Polling rate must be 125, 500, 1000 or omitted')
        await self.save_if(self.preferences.set_profile_polling(model, profile, polling))
        session = self.supervisor.sessions.get(model)
        if session is not None and session.ready:
            session.notify_polling_change()
        return {'model': model, 'profile_polling': self.preferences.profile_polling(model), 'warning': self.warning}

    async def set_profile_sensitivity(self, model, request):
        sensitivity = request.get('sensitivity')
        profile = self.tuned_profile(request, sensitivity)
        if sensitivity is not None and type(sensitivity) is not int:
            raise ValueError('Sensitivity must be an integer percentage (25..300) or omitted')
        await self.save_if(self.preferences.set_profile_sensitivity(model, profile, sensitivity))
        return {'model': model, 'profile_sensitivity': self.preferences.profile_sensitivity(model),
                'warning': self.warning}

    # The mouse itself, through its running session (see device_controls).

    def live_session(self, model):
        session = self.supervisor.running(model)
        if session is None or not session.ready:
            raise ValueError('Gillete is not connected to this mouse right now. Move it to wake it, '
                             'or take it over on the Status tab.')
        if session.sleeping:
            raise ValueError('This mouse is asleep right now. Move it to wake it, then try again.')
        return session

    async def live_settings(self, model):
        session = self.live_session(model)
        return settings_view(await session.read_settings(), model, session.device.product_id)

    async def keep_dpi(self, model, request):
        keep = request.get('keep')
        if type(keep) is not bool:
            raise ValueError('Choose whether to keep the DPI')
        session = self.supervisor.sessions.get(model)
        awake = session is not None and session.ready and not session.sleeping
        self.preferences.set_keep(model, keep, (await self.live_settings(model))['dpi'] if keep and awake else None)
        await self.save()
        return {'model': model, **self.view(model)}

    async def read(self, model, _request):
        return {**await self.live_settings(model), **self.view(model)}

    async def apply(self, model, request):
        session = self.live_session(model)
        reviewed, draft = request.get('reviewed'), request.get('draft')
        if (not isinstance(reviewed, dict) or not isinstance(draft, dict)
                or set(draft) - {field.name for field in fields(SettingsDraft)}
                or any(not isinstance(value, str) for value in reviewed.values())):
            raise ValueError('Invalid settings change')
        change = settings_draft(draft)
        result = await session.apply_settings(reviewed, change)
        # With another polling rate alone, nobody chose the DPI that is on the mouse, and it does not replace the
        # saved one. The editor's dialog for stages and polling sends every field, so what was written counts, too.
        only_polling = isinstance(result, dict) and set(result.get('after', ())) == {'polling'}
        chosen = not only_polling and any(value is not None for value in (change.dpi, change.stages, change.active))
        if chosen and change.dpi is not None:
            await self.save_if(self.preferences.remember(model, change.dpi))
        with already_saved(READ_BACK):
            view = await self.live_settings(model)
        await self.save_if(chosen and self.preferences.remember(model, view['dpi']))
        return {**view, **self.view(model)}

    async def read_power(self, model, _request):
        return {**await self.live_session(model).read_power(),
                'profile_polling': self.preferences.profile_polling(model),
                'profile_sensitivity': self.preferences.profile_sensitivity(model)}

    async def apply_power(self, model, request):
        session = self.live_session(model)
        preset = request.get('preset')
        if preset not in (None, 'max-battery'):
            raise ValueError('Unknown power preset')
        base = PowerDraft() if preset is None else max_battery_preset(session.device.product_id)
        draft = draft_from(request, base, also=('preset', 'polling'), subject='power')
        polling = request.get('polling')
        if polling is not None and (type(polling) is not int or polling not in POLLING):
            raise ValueError('Polling rate must be 125, 500 or 1000 Hz')
        outcome = await session.apply_power(draft, polling=polling)
        with already_saved(READ_BACK, outcome):
            view = await self.read_power(model, {})
        return {**view, 'outcome': outcome.get('status', 'applied')}

    async def read_extras(self, model, _request):
        return await self.live_session(model).read_extras()

    async def apply_extras(self, model, request):
        session = self.live_session(model)
        draft = draft_from(request, ExtrasDraft(), subject='scroll or sensor')
        outcome = await session.apply_extras(draft)
        with already_saved(READ_BACK, outcome):
            view = await session.read_extras()
        answer = {**view, 'outcome': outcome.get('status', 'applied')}
        if session.device.product_id == V2_PRODUCT:
            saved = self.preferences.sensor_target(model)
            await self.save_if(self.preferences.remember_sensor(model, sensor_to_restore(draft, view, saved)))
            if draft.smart_tracking is False and view.get('smart_tracking'):
                answer['notice'] = TRACKING_STAYS
        return answer
