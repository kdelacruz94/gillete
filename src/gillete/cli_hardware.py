"""The `power` and `extras` commands: one table row per setting, one line per report entry.

To add a setting, add its row to POWER_OPTIONS or EXTRAS_OPTIONS and its line to the report.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from dataclasses import dataclass
import json
from typing import Any

from . import control_client
from .hardware_extras import (LANDING_STEPS, LIFT_SETTING_BY_NAME, LIFT_STEPS, SCROLL_LEVELS, WHEEL_MODE_ALIASES,
                              WHEEL_MODES)
from .mapping_view import MODEL_NAMES
from .model import MODELS
from .profile_transfer import visible

SHORT_NAMES = dict(zip(('v2', 'v3'), MODELS, strict=True))


def add_model(parser, *, required=False, help=None):
    parser.add_argument('--model', required=required, choices=tuple(SHORT_NAMES), help=help)


def chosen_model(args):
    return SHORT_NAMES[args.model] if args.model else None


@dataclass(frozen=True)
class Option:
    """One command-line option and the service setting it changes."""

    flag: str
    setting: str
    help: str
    type: Any = None
    choices: tuple | None = None
    on_off: bool = False

    @property
    def dest(self):
        return self.flag.lstrip('-').replace('-', '_')

    def add(self, parser):
        choices = ('on', 'off') if self.on_off else self.choices
        parser.add_argument(self.flag, type=self.type, choices=choices, help=self.help)

    def value(self, args):
        given = getattr(args, self.dest)
        return given == 'on' if self.on_off and given is not None else given


POWER_OPTIONS = (
    Option('--preset', 'preset', 'Recommended maximum-battery hardware preset', choices=('max-battery',)),
    Option('--sleep-seconds', 'idle_sleep_seconds', 'Hardware idle sleep timeout (60..900 s)', type=int),
    Option('--low-power', 'low_power_percent', 'Low-power mode battery threshold (5..100%%)', type=int),
    Option('--polling', 'polling', 'Receiver polling rate in Hz', type=int, choices=(125, 500, 1000)),
    Option('--battery-curve', 'battery_curve', 'V2 AA battery chemistry discharge curve',
           choices=('alkaline', 'nimh', 'lithium')),
    Option('--rgb-brightness', 'rgb_brightness', 'V3 Pro RGB brightness (0..100%%)', type=int),
    Option('--led-max-battery', 'led_max_battery_brightness', 'V3 Pro max LED brightness on battery (0..100%%)', type=int),
    Option('--smart-dim', 'smart_illumination', 'V3 Pro lights when idle: off, dimmed to a quarter or half, or never dimmed (disabled)',
           choices=('off', 'quarter', 'half', 'disabled')),
    Option('--effect', 'chroma_effect', 'V3 Pro Chroma quick RGB lighting effect',
           choices=('off', 'static', 'breathing', 'spectrum', 'reactive')),
    Option('--color', 'chroma_color', 'V3 Pro Chroma effect hex color (#RRGGBB)'),
)
EXTRAS_OPTIONS = (
    # argparse converts before it checks the choices, so the old name works without being offered.
    Option('--wheel-mode', 'wheel_mode', 'V3 Pro wheel mode', type=lambda name: WHEEL_MODE_ALIASES.get(name, name),
           choices=tuple(WHEEL_MODES.values())),
    Option('--wheel-button-modes', 'wheel_button_modes', 'V3 Pro wheel modes that the button behind the wheel steps through, '
           f'with commas between them (all: {",".join(WHEEL_MODES.values())}). The others cannot be chosen at all'),
    Option('--smart-reel-auto', 'smart_reel_auto', 'V3 Pro Smart-Reel auto-switch', on_off=True),
    Option('--smart-reel-level', 'smart_reel_level', 'V3 Pro Smart-Reel sensitivity (0..4); higher spins free more easily', type=int,
           choices=tuple(SCROLL_LEVELS)),
    Option('--scroll-stage', 'scroll_stage', 'V3 Pro HyperScroll haptic preset',
           choices=('standard', 'distinct', 'ultra_fine', 'adaptive', 'smooth_scroll', 'custom')),
    Option('--scroll-accel', 'scroll_acceleration', 'V3 Pro scroll acceleration', on_off=True),
    Option('--scroll-accel-level', 'scroll_accel_level', 'V3 Pro scroll acceleration level (0..4)', type=int,
           choices=tuple(SCROLL_LEVELS)),
    Option('--browsing-mode', 'scroll_browsing_mode', 'V3 Pro haptic browsing mode', on_off=True),
    Option('--smart-tracking', 'smart_tracking', 'Optical sensor Smart Tracking', on_off=True),
    Option('--lift-off', 'lift_off_distance',
           'Optical sensor lift-off distance. The asymmetric pairs are for the V2. Separate distances for lift-off '
           'and landing turn Smart Tracking on', choices=tuple(LIFT_SETTING_BY_NAME)),
    Option('--lift-off-steps', 'lift_off_steps', 'Separate lift-off distance (2..26)', type=int,
           choices=tuple(LIFT_STEPS)),
    Option('--landing-steps', 'landing_steps', 'Separate landing distance (1..25), lower than the lift-off one',
           type=int, choices=tuple(LANDING_STEPS)),
)


def add_power(commands):
    power = commands.add_parser('power', help='Inspect or tune hardware sleep, low-power, polling and RGB settings')
    add_model(power, help='Target only one mouse model')
    power.add_argument('--json', action='store_true', help='Print the hardware power report as JSON')
    power.set_defaults(run=lambda args, store: read_report('power-read', print_power_report, args, store))
    actions = power.add_subparsers(dest='power_action')
    add_set(actions, POWER_OPTIONS, 'Apply journaled, readback-verified hardware power/RGB settings', set_power)
    polling = actions.add_parser('polling', help='Configure flash-safe per-profile polling rate override')
    add_model(polling, required=True)
    polling.add_argument('--profile', required=True, help='Profile name or ID')
    polling.add_argument('--hz', required=True, choices=('125', '500', '1000', 'off'),
                         help='Polling rate while this profile is active, or off to clear. '
                              'A profile without one leaves the mouse at the last rate.')
    polling.add_argument('--json', action='store_true', help='Print result as JSON')
    polling.set_defaults(run=lambda args, store: set_profile_rule('polling', args.hz, ' Hz', args, store))
    sensitivity = actions.add_parser('sensitivity', help='Configure instant per-profile pointer sensitivity percentage')
    add_model(sensitivity, required=True)
    sensitivity.add_argument('--profile', required=True, help='Profile name or ID')
    sensitivity.add_argument('--percent', required=True, type=percent_or_off, metavar='PERCENT',
                             help='Sensitivity percentage (25..300), or off to reset to 100%%')
    sensitivity.add_argument('--json', action='store_true', help='Print result as JSON')
    sensitivity.set_defaults(run=lambda args, store: set_profile_rule('sensitivity', args.percent, '%', args, store))


def add_extras(commands):
    extras = commands.add_parser('extras', help='Inspect or tune V3 HyperScroll Pro and V2/V3 optical sensor settings')
    add_model(extras, help='Target only one mouse model')
    extras.add_argument('--json', action='store_true', help='Print the scroll and sensor report as JSON')
    extras.set_defaults(run=lambda args, store: read_report('extras-read', print_extras_report, args, store))
    actions = extras.add_subparsers(dest='extras_action')
    add_set(actions, EXTRAS_OPTIONS, 'Apply journaled, readback-verified scroll or sensor settings', set_extras)


def add_set(actions, options, help, run):
    parser = actions.add_parser('set', help=help)
    add_model(parser, required=True)
    for option in options:
        option.add(parser)
    parser.add_argument('--json', action='store_true', help='Print result as JSON')
    parser.set_defaults(run=run)


def percent_or_off(value):
    if value != 'off' and not value.isdecimal():
        raise argparse.ArgumentTypeError(f"{value!r} is neither a whole percentage nor 'off'")
    return value


def ask(command, args, store, **fields):
    """One request to the running service. A custom --config must match the service's own."""
    return asyncio.run(control_client.request(command, config_path=store.path if args.config else None, **fields))


def profile_names(store) -> dict[str, str]:
    """The saved profiles' names by ID. Without a readable file the service goes on, and so does the command."""
    try:
        return {identifier: profile.name for identifier, profile in store.read().profiles.items()}
    except (OSError, ValueError):
        return {}


def profile_id(given, store):
    """The ID of the profile a --profile option names. What is not found is left for the service to refuse."""
    if given in (None, 'automatic'):
        return given
    names = profile_names(store)
    if given in names:
        return given
    matches = sorted(identifier for identifier, name in names.items() if name == given)
    if len(matches) > 1:
        raise ValueError(f'{len(matches)} profiles have this name. Give the ID of one: {", ".join(matches)}')
    return matches[0] if matches else given


def with_profile_names(info, store):
    """A mouse's report with names in place of the IDs its per-profile values are kept by."""
    names = profile_names(store)
    shared = Counter(names.values())

    def label(identifier):
        if identifier not in names:
            return visible(identifier) + (' (deleted)' if names else '')
        name = names[identifier]
        return visible(name if shared[name] == 1 else f'{name} ({identifier})')
    return info | {key: {label(identifier): value for identifier, value in info[key].items()}
                   for key in ('profile_polling', 'profile_sensitivity') if info.get(key)}


def chosen_settings(options, args):
    return {option.setting: value for option in options if (value := option.value(args)) is not None}


def set_power(args, store):
    if args.color is not None and args.effect is None:
        raise ValueError("--color requires --effect (e.g. --effect static --color '#00ff00')")
    settings = chosen_settings(POWER_OPTIONS, args)
    if not settings:
        raise ValueError('Choose --preset max-battery or at least one setting to change')
    return apply_settings('power-apply', settings, print_power_report, args, store)


def set_extras(args, store):
    settings = chosen_settings(EXTRAS_OPTIONS, args)
    if not settings:
        raise ValueError('Choose at least one scroll or sensor setting to change')
    return apply_settings('extras-apply', settings, print_extras_report, args, store)


def apply_settings(command, settings, report, args, store):
    model = chosen_model(args)
    results = {model: ask(command, args, store, model=model, settings=settings)}
    if args.json:
        print(json.dumps(results, indent=2))
    else:
        report({model: with_profile_names(info, store) for model, info in results.items()}, MODEL_NAMES)
    return 0


def read_report(command, report, args, store):
    """Read each chosen mouse; one that is asleep or absent must not hide the other."""
    results = {}
    for model in ([chosen_model(args)] if args.model else MODELS):
        try:
            results[model] = ask(command, args, store, model=model)
        except RuntimeError as error:
            results[model] = {'error': str(error)}
    if args.json:
        print(json.dumps(results, indent=2))
    else:
        report({model: with_profile_names(info, store) for model, info in results.items()}, MODEL_NAMES)
    return 1 if all('error' in info for info in results.values()) else 0


def set_profile_rule(kind, given, unit, args, store):
    """Per-profile polling or sensitivity: `off` clears the profile's own value."""
    model = chosen_model(args)
    value = None if given == 'off' else int(given)
    result = ask(f'{kind}-profile', args, store, model=model, settings={'profile': profile_id(args.profile, store), kind: value})
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    rules = rules_text(with_profile_names(result, store).get(f'profile_{kind}') or {}, unit) or 'none'
    print(f'{MODEL_NAMES[model]} profile {kind}: {rules}')
    if result.get('warning'):
        print(f"  Warning: {result['warning']}")
    return 0


# ---- Reports: (setting in the service's answer, label, how to show its value) --------------------

def on_off(value):
    return 'on' if value else 'off'


def with_level(value, info, level):
    return on_off(value) + (f' (level {info[level]})' if level in info else '')


def effect_text(name, effect):
    colors = f"({','.join(effect['colors'])})" if effect.get('colors') else ''
    return f"{name}={effect['effect']}{colors}"


def rules_text(rules, unit):
    return ', '.join(f'{profile}={value}{unit}' for profile, value in sorted(rules.items()))


POWER_REPORT = (
    ('polling_hz', 'Polling rate', lambda v, _: f'{v} Hz'),
    ('battery_percent', 'Battery',
     lambda v, info: f"{v}%" + (f" ({info['charging_status']})" if 'charging_status' in info else '')),
    ('idle_sleep_seconds', 'Idle sleep timeout', lambda v, _: f'{v} s ({v / 60:.1f} min)'),
    ('low_power_percent', 'Low-power mode at', lambda v, info: f"{v}%{' [ACTIVE]' if info.get('low_power_active') else ''}"),
    ('battery_curve', 'Battery curve', lambda v, _: v),
    ('led_max_battery_brightness', 'LED max on battery', lambda v, _: v and f"{v['percent']}%"),
    ('smart_illumination', 'Smart illumination', lambda v, _: f"{on_off(v['enabled'])} ({v['mode']})"),
    ('time_to_dim', 'Time to dim', lambda v, _: f"{on_off(v['enabled'])} ({v['seconds']} s -> {v['dim_brightness']})"),
    ('chroma_brightness', 'RGB brightness', lambda v, _: v and ', '.join(f"{k}={b['percent']}%" for k, b in v.items())),
    ('chroma_effects', 'RGB effects', lambda v, _: v and ', '.join(effect_text(k, e) for k, e in v.items())),
    ('profile_polling', 'Profile polling', lambda v, _: v and rules_text(v, ' Hz')),
    ('profile_sensitivity', 'Profile speed', lambda v, _: v and rules_text(v, '%')),
    ('outcome', 'Outcome', lambda v, _: v),
)
EXTRAS_REPORT = (
    ('wheel_mode', 'Wheel mode', lambda v, _: v),
    ('wheel_button_modes', 'Wheel button', lambda v, _: v.replace(',', ', ')),
    ('smart_reel_auto', 'Smart-Reel auto', lambda v, info: with_level(v, info, 'smart_reel_level')),
    ('smart_reel_level', 'Smart-Reel level', lambda v, info: None if 'smart_reel_auto' in info else v),
    ('scroll_stage', 'HyperScroll preset', lambda v, _: f"{v['name']} (stage {v['stage']})"),
    ('scroll_stage_info', 'Available presets', lambda v, _: ', '.join(v.get('stages') or ())),
    ('scroll_acceleration', 'Scroll accel', lambda v, info: with_level(v, info, 'scroll_accel_level')),
    ('scroll_accel_level', 'Scroll accel level', lambda v, info: None if 'scroll_acceleration' in info else v),
    ('scroll_browsing_mode', 'Browsing mode', lambda v, _: on_off(v)),
    ('smart_tracking', 'Smart Tracking', lambda v, _: on_off(v)),
    ('lift_off_distance', 'Lift-off distance',
     lambda v, _: v['distance'] + (f" (lift-off {v['lift']}, landing {v['landing']})" if 'lift' in v else '')),
    ('outcome', 'Outcome', lambda v, _: v),
    ('notice', 'Note', lambda v, _: v),
    ('unsupported', 'Unavailable', lambda v, _: ', '.join(sorted(v))),
)


def print_report(results, model_names, rows):
    for model, info in results.items():
        print(f'{model_names[model]}:')
        if 'error' in info:
            print(f"  {info['error']}")
            continue
        for setting, label, show in rows:
            text = show(info[setting], info) if setting in info else None
            if text or text == 0:
                print(f"  {label + ':':<20}{text}")
        for tip in info.get('recommendations') or ():
            print(f'  Tip: {tip}')


def print_power_report(results, model_names):
    print_report(results, model_names, POWER_REPORT)


def print_extras_report(results, model_names):
    print_report(results, model_names, EXTRAS_REPORT)
