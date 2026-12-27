"""Battery reports for one mouse session and their presentation to local clients."""

import asyncio
from dataclasses import asdict, dataclass

from .model import MODELS
from .protocol import Command, ProtocolError

BATTERY_QUERY = Command(7, 0x80, bytes(2))
# Active wireless refresh cadence: 60 minutes normally (>30%), 20 minutes
# between 21% and 30%, 10 minutes at or below LOW_PERCENT. A timer alone never
# sends a radio query to a wireless mouse.
REFRESH_SECONDS = 3600
MEDIUM_REFRESH_SECONDS = 1200
LOW_REFRESH_SECONDS = 600
WIRED_REFRESH_SECONDS = 300
MEDIUM_PERCENT = 30
LOW_PERCENT = 20


def refresh_interval(percent: int | None, *, wired: bool = False) -> float:
    if wired:
        return min(REFRESH_SECONDS, WIRED_REFRESH_SECONDS)
    if percent is not None and percent <= LOW_PERCENT:
        return min(REFRESH_SECONDS, LOW_REFRESH_SECONDS)
    if percent is not None and percent <= MEDIUM_PERCENT:
        return min(REFRESH_SECONDS, MEDIUM_REFRESH_SECONDS)
    return REFRESH_SECONDS


def percentage(payload: bytes) -> int:
    if len(payload) != 2:
        raise ProtocolError('Unexpected battery report size')
    return round(payload[1] * 100 / 255)


def read_percent(io) -> int | None:
    """An optional read must never interrupt remapping, including during shutdown."""
    try:
        return percentage(io.execute(BATTERY_QUERY))
    except (OSError, ProtocolError):
        return None


@dataclass
class Battery:
    percent: int | None = None
    sampled_at: float = 0
    failed: bool = False

    def record(self, percent, now):
        self.failed = percent is None
        if not self.failed:
            self.percent, self.sampled_at = percent, now

    def status(self, now):
        if self.percent is None:
            return None
        age = max(0, int(now - self.sampled_at))
        return {'percent': self.percent, 'age_seconds': age,
                'stale': self.failed or age >= 2 * REFRESH_SECONDS}


def miss_delay(misses: int, usual: float) -> float:
    """After an unanswered query: a minute, then five, then the usual interval."""
    return min(usual, {1: 60, 2: 300}.get(misses, usual))


async def watch(session, used: asyncio.Event):
    """Keep one running session's reading fresh.

    A cached reconnect or a cable session has no fresh inspection reading. The
    mouse just answered the mode check, so ask once now. Thereafter a timer
    alone never sends a packet over the radio: `used` must be set by input too.
    A fresh receiver inspection already tried, even if it failed.
    """
    wired = session.device.product_id == 0xE7
    delay = 0 if wired or session.cached_inspection else refresh_interval(session.battery.percent, wired=wired)
    misses = 0
    while True:
        if delay:
            await asyncio.sleep(delay)
            if not wired:
                used.clear()
                await used.wait()
        if session.busy:
            delay = 1
            continue
        percent = await session.hardware_call(read_percent, session.io)
        session.record_battery(percent)
        delay = refresh_interval(session.battery.percent, wired=wired)
        misses = 0 if percent is not None else misses + 1
        if misses:
            delay = miss_delay(misses, delay)


@dataclass(frozen=True)
class BatteryView:
    detail: str
    label: str = ''
    percent: int | None = None
    age_seconds: int | None = None
    stale: bool = False
    low: bool = False


def view(model, state):
    """One explanation for the editor, the CLI and the bar. Never infer charging."""
    if state is None:
        return BatteryView('Gillete service unavailable')
    if not state.get('active'):
        return BatteryView('Waiting for the mouse' if state.get('requested') else 'Software control off')
    reading = state.get('battery')
    wired = (state.get('transport') or {}).get('product') == 0xE7
    if not reading:
        return BatteryView('USB connected · level unavailable' if wired else 'Battery level unavailable')
    percent, age = reading['percent'], reading['age_seconds']
    stale = reading['stale'] or bool(state.get('waking'))
    low = percent <= LOW_PERCENT
    when = 'just now' if age < 60 else f'{age // 60} min ago' if age < 3600 else f'{age // 3600} h ago'
    detail = f'{"Last reported" if stale else "Battery"} {percent}% · {when}'
    if wired:
        detail += ' · USB connected'
    if stale:
        detail += ' · waiting for a new reading'
    elif low and not wired:
        detail += ' · replace the AA' if model == MODELS[0] else ' · charge via USB-C'
    return BatteryView(detail, ('~' if stale else '') + f'{percent}%', percent, age, stale, low)


def summary(status):
    """Only battery data crosses into the widget, even if status includes focus or profile details."""
    return {model: asdict(view(model, status['devices'][model])) for model in MODELS}
