import argparse
import asyncio
import json
import sys

from . import build_identity
from .devices import discover
from .examples import example_profiles
from .macros import KeyLedger, MacroRunner, RecordingOutput
from .model import ConfigurationError
from .model import MODELS
from .profiles import ProfileStore


def main(argv=None):
    parser = argparse.ArgumentParser(prog="gillete")
    parser.add_argument("--config", help="Alternate profiles.json path")
    parser.add_argument("--version", action="version", version=build_identity(), help="Show which build this is and exit")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("devices", help="Read-only connected-device discovery")
    battery = sub.add_parser('battery', help='Show battery levels from the service without waking the mice')
    battery.add_argument('--json', action='store_true', help='Print just the battery data as JSON')
    power = sub.add_parser('power', help='Inspect or tune hardware sleep, low-power, polling and RGB settings')
    power.add_argument('--model', choices=('v2', 'v3'), help='Target only one mouse model')
    power.add_argument('--json', action='store_true', help='Print the hardware power report as JSON')
    power_sub = power.add_subparsers(dest='power_action')
    power_set = power_sub.add_parser('set', help='Apply journaled, readback-verified hardware power/RGB settings')
    power_set.add_argument('--model', required=True, choices=('v2', 'v3'))
    power_set.add_argument('--preset', choices=('max-battery',), help='Recommended maximum-battery hardware preset')
    power_set.add_argument('--sleep-seconds', type=int, help='Hardware idle sleep timeout (60..900 s)')
    power_set.add_argument('--low-power', type=int, help='Low-power mode battery threshold (5..100%%)')
    power_set.add_argument('--polling', type=int, choices=(125, 500, 1000), help='Receiver polling rate in Hz')
    power_set.add_argument('--battery-curve', choices=('alkaline', 'nimh', 'lithium'),
                           help='V2 AA battery chemistry discharge curve')
    power_set.add_argument('--rgb-brightness', type=int, help='V3 Pro RGB brightness (0..100%%)')
    power_set.add_argument('--led-max-battery', type=int, help='V3 Pro max LED brightness on battery (0..100%%)')
    power_set.add_argument('--smart-dim', choices=('off', 'quarter', 'half', 'disabled'),
                           help='V3 Pro smart illumination dimming mode')
    power_set.add_argument('--effect', choices=('off', 'static', 'breathing', 'spectrum', 'reactive'),
                           help='V3 Pro Chroma quick RGB lighting effect')
    power_set.add_argument('--color', help='V3 Pro Chroma effect hex color (#RRGGBB)')
    power_set.add_argument('--json', action='store_true', help='Print result as JSON')
    power_poll = power_sub.add_parser('polling', help='Configure flash-safe per-profile polling rate override')
    power_poll.add_argument('--model', required=True, choices=('v2', 'v3'))
    power_poll.add_argument('--profile', required=True, help='Profile ID')
    power_poll.add_argument('--hz', required=True, choices=('125', '500', '1000', 'off'),
                            help='Polling rate for this profile, or off to clear')
    power_poll.add_argument('--json', action='store_true', help='Print result as JSON')
    power_sens = power_sub.add_parser('sensitivity', help='Configure instant per-profile pointer sensitivity percentage')
    power_sens.add_argument('--model', required=True, choices=('v2', 'v3'))
    power_sens.add_argument('--profile', required=True, help='Profile ID')
    power_sens.add_argument('--percent', required=True,
                            help='Sensitivity percentage (25..300), or off to reset to 100%%')
    power_sens.add_argument('--json', action='store_true', help='Print result as JSON')
    extras = sub.add_parser('extras', help='Inspect or tune V3 HyperScroll Pro and V2/V3 optical sensor settings')
    extras.add_argument('--model', choices=('v2', 'v3'), help='Target only one mouse model')
    extras.add_argument('--json', action='store_true', help='Print the scroll and sensor report as JSON')
    extras_sub = extras.add_subparsers(dest='extras_action')
    extras_set = extras_sub.add_parser('set', help='Apply journaled, readback-verified scroll or sensor settings')
    extras_set.add_argument('--model', required=True, choices=('v2', 'v3'))
    extras_set.add_argument('--wheel-mode', choices=('tactile', 'free_spin', 'smart_reel'),
                            help='V3 Pro wheel mode')
    extras_set.add_argument('--smart-reel-auto', choices=('on', 'off'),
                            help='V3 Pro Smart-Reel auto-switch')
    extras_set.add_argument('--smart-reel-level', type=int, choices=(1, 2, 3, 4, 5),
                            help='V3 Pro Smart-Reel threshold level (1..5)')
    extras_set.add_argument('--scroll-stage',
                            choices=('standard', 'distinct', 'ultra_fine', 'adaptive', 'smooth_scroll', 'custom'),
                            help='V3 Pro HyperScroll haptic preset')
    extras_set.add_argument('--scroll-accel', choices=('on', 'off'), help='V3 Pro scroll acceleration')
    extras_set.add_argument('--scroll-accel-level', type=int, choices=(1, 2, 3, 4, 5),
                            help='V3 Pro scroll acceleration level (1..5)')
    extras_set.add_argument('--browsing-mode', choices=('on', 'off'), help='V3 Pro haptic browsing mode')
    extras_set.add_argument('--smart-tracking', choices=('on', 'off'), help='Optical sensor Smart Tracking')
    extras_set.add_argument('--lift-off',
                            choices=('low', 'medium', 'high', 'asymmetric_1_2', 'asymmetric_1_3', 'asymmetric_2_3'),
                            help='Optical sensor lift-off / asymmetric cut-off distance')
    extras_set.add_argument('--json', action='store_true', help='Print result as JSON')
    snapshot = sub.add_parser("snapshot", help="Read-only hardware metadata and binding snapshot")
    snapshot.add_argument("--product", required=True, type=lambda x: int(x, 16), choices=(0xB4, 0xE8, 0xE7))
    recovery = sub.add_parser("recover", help="Explicitly restore a matching mouse from its recovery journal")
    recovery.add_argument("--product", type=lambda x: int(x, 16), choices=(0xB4, 0xE8, 0xE7))
    recovery.add_argument("journal", nargs="?")
    recovery.add_argument("--list", action="store_true",
                          help="List interrupted recovery journals and their next step; restores nothing")
    sub.add_parser("validate", help="Validate local profiles without activating them")
    example = sub.add_parser("example", help="Preview a requested macro using simulated output")
    example.add_argument("name", choices=("excel", "vscode", "herdr"))
    gui = sub.add_parser("gui", help="Open the native profile editor")
    gui.add_argument('--background', action='store_true', help='Start in the tray when available')
    gui.add_argument('--start-service', action='store_true', help='Also start the service, using saved startup mouse choices')
    gui.add_argument('--layout', choices=('a', 'classic'), help='Window layout: a (the redesigned window, the default) or classic; '
                     'also set by GILLETE_LAYOUT')
    daemon = sub.add_parser('daemon', help='Run the user service; startup mouse choices are off by default')
    daemon.add_argument('--trace-controls', action='store_true', help='Expose bounded mouse-control edges in status for an isolated acceptance test')
    control = sub.add_parser('control', help='Control the user service')
    control.add_argument('action', choices=('status', 'enable', 'disable', 'pin', 'stop-actions', 'shutdown',
                                            'inter-device-hypershift', 'notifications'))
    control.add_argument('--model', choices=('v2', 'v3'))
    control.add_argument('--profile', help='Profile ID, or automatic')
    control.add_argument('--state', choices=('on', 'off'), help='Toggle value for inter-device-hypershift or notifications')
    args = parser.parse_args(argv)
    if args.command == "recover":
        if args.list and (args.product is not None or args.journal is not None):
            parser.error("recover --list takes no --product or journal; it restores nothing")
        if not args.list and (args.product is None or args.journal is None):
            parser.error("recover needs --product and a journal, or --list")
    from pathlib import Path
    store = ProfileStore(Path(args.config) if args.config else None)
    try:
        if args.command == "devices":
            print(json.dumps([d.json() for d in discover()], indent=2))
        elif args.command == 'battery':
            from .battery import summary
            from .mapping_view import MODEL_NAMES
            from .service import request
            levels = summary(asyncio.run(request('status', config_path=store.path if args.config else None)))
            if args.json:
                print(json.dumps(levels))
            else:
                for model, level in levels.items():
                    print(f"{MODEL_NAMES[model]} · {level['detail']}")
        elif args.command == 'power':
            from .mapping_view import MODEL_NAMES
            from .service import request
            cfg = store.path if args.config else None
            if args.power_action == 'set':
                model = MODELS[0 if args.model == 'v2' else 1]
                payload = {}
                for key, value in (('preset', args.preset),
                                   ('idle_sleep_seconds', args.sleep_seconds),
                                   ('low_power_percent', args.low_power),
                                   ('battery_curve', args.battery_curve),
                                   ('polling', args.polling),
                                   ('rgb_brightness', args.rgb_brightness),
                                   ('led_max_battery_brightness', args.led_max_battery),
                                   ('smart_illumination', args.smart_dim),
                                   ('chroma_effect', args.effect),
                                   ('chroma_color', args.color)):
                    if value is not None:
                        payload[key] = value
                if args.color is not None and args.effect is None:
                    raise ValueError('--color requires --effect (e.g. --effect static --color #00ff00)')
                if not payload:
                    raise ValueError('Choose --preset max-battery or at least one setting to change')
                info = asyncio.run(request('power-apply', model=model, settings=payload, config_path=cfg))
                if args.json:
                    print(json.dumps({model: info}, indent=2))
                else:
                    print_power_report({model: info}, MODEL_NAMES)
            elif args.power_action == 'polling':
                model = MODELS[0 if args.model == 'v2' else 1]
                hz = None if args.hz == 'off' else int(args.hz)
                result = asyncio.run(request('polling-profile', model=model,
                                             settings={'profile': args.profile, 'polling': hz}, config_path=cfg))
                if args.json:
                    print(json.dumps(result, indent=2))
                else:
                    rules = result.get('profile_polling') or {}
                    summary = ', '.join(f'{k}={v} Hz' for k, v in sorted(rules.items())) or 'none'
                    print(f"{MODEL_NAMES[model]} profile polling: {summary}")
                    if result.get('warning'):
                        print(f"  Warning: {result['warning']}")
            elif args.power_action == 'sensitivity':
                model = MODELS[0 if args.model == 'v2' else 1]
                pct = None if args.percent == 'off' else int(args.percent)
                result = asyncio.run(request('sensitivity-profile', model=model,
                                             settings={'profile': args.profile, 'sensitivity': pct}, config_path=cfg))
                if args.json:
                    print(json.dumps(result, indent=2))
                else:
                    rules = result.get('profile_sensitivity') or {}
                    summary = ', '.join(f'{k}={v}%' for k, v in sorted(rules.items())) or 'none'
                    print(f"{MODEL_NAMES[model]} profile sensitivity: {summary}")
                    if result.get('warning'):
                        print(f"  Warning: {result['warning']}")
            else:
                targets = [MODELS[0 if args.model == 'v2' else 1]] if args.model else list(MODELS)
                results = {}
                for model in targets:
                    try:
                        results[model] = asyncio.run(request('power-read', model=model, config_path=cfg))
                    except RuntimeError as error:
                        results[model] = {'error': str(error)}
                if args.json:
                    print(json.dumps(results, indent=2))
                else:
                    print_power_report(results, MODEL_NAMES)
                if results and all('error' in info for info in results.values()):
                    return 1
        elif args.command == 'extras':
            from .mapping_view import MODEL_NAMES
            from .service import request
            cfg = store.path if args.config else None
            if args.extras_action == 'set':
                model = MODELS[0 if args.model == 'v2' else 1]
                payload = {}
                for key, value in (('wheel_mode', args.wheel_mode),
                                   ('smart_reel_auto', None if args.smart_reel_auto is None else args.smart_reel_auto == 'on'),
                                   ('smart_reel_level', args.smart_reel_level),
                                   ('scroll_stage', args.scroll_stage),
                                   ('scroll_acceleration', None if args.scroll_accel is None else args.scroll_accel == 'on'),
                                   ('scroll_accel_level', args.scroll_accel_level),
                                   ('scroll_browsing_mode', None if args.browsing_mode is None else args.browsing_mode == 'on'),
                                   ('smart_tracking', None if args.smart_tracking is None else args.smart_tracking == 'on'),
                                   ('lift_off_distance', args.lift_off)):
                    if value is not None:
                        payload[key] = value
                if not payload:
                    raise ValueError('Choose at least one scroll or sensor setting to change')
                info = asyncio.run(request('extras-apply', model=model, settings=payload, config_path=cfg))
                if args.json:
                    print(json.dumps({model: info}, indent=2))
                else:
                    print_extras_report({model: info}, MODEL_NAMES)
            else:
                targets = [MODELS[0 if args.model == 'v2' else 1]] if args.model else list(MODELS)
                results = {}
                for model in targets:
                    try:
                        results[model] = asyncio.run(request('extras-read', model=model, config_path=cfg))
                    except RuntimeError as error:
                        results[model] = {'error': str(error)}
                if args.json:
                    print(json.dumps(results, indent=2))
                else:
                    print_extras_report(results, MODEL_NAMES)
                if results and all('error' in info for info in results.values()):
                    return 1
        elif args.command == 'daemon':
            import logging
            from .service import Daemon
            # journald (or the terminal) captures stderr under every launch path.
            logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                                format='%(levelname)s %(name)s: %(message)s')
            asyncio.run(Daemon(store, trace_controls=args.trace_controls).run())
        elif args.command == 'control':
            from .service import request
            cfg = store.path if args.config else None
            if args.action in ('inter-device-hypershift', 'notifications'):
                if args.state is None:
                    raise ValueError(f'control {args.action} requires --state on or --state off')
                result = asyncio.run(request(args.action, settings={'enabled': args.state == 'on'}, config_path=cfg))
                print(json.dumps(result, indent=2))
            else:
                model = MODELS[0 if args.model == 'v2' else 1] if args.model else None
                result = asyncio.run(request(args.action, model=model, profile=args.profile, config_path=cfg))
                print(json.dumps(result if args.action == 'status' else result['devices'], indent=2))
        elif args.command == "recover" and args.list:
            list_interrupted()
        elif args.command in {"snapshot", "recover"}:
            from .hid import snapshot_device
            matches = [d for d in discover() if d.product_id == args.product]
            if len(matches) != 1:
                raise ConfigurationError("Connect exactly one receiver or cable of the requested model")
            if args.command == "snapshot":
                print(json.dumps(snapshot_device(matches[0]), indent=2))
            else:
                from .hardware import restore
                result = restore(matches[0], Path(args.journal))
                print(result['status'])
        elif args.command == "validate":
            config = store.read()
            config.validate()
            print(f"Valid configuration: {len(config.profiles)} profiles, revision {config.revision}")
        elif args.command == "example":
            async def preview():
                output = RecordingOutput()
                runner = MacroRunner(KeyLedger(output))
                profile = example_profiles()[{"excel": 0, "vscode": 1, "herdr": 2}[args.name]]
                await runner.start("preview", profile.common.normal["side_1"])
                await asyncio.gather(*runner.jobs.values())
                print(json.dumps({"simulated": True, "events": output.events}, indent=2))
            asyncio.run(preview())
        else:
            from .gui import start
            return start(store, background=getattr(args, 'background', False),
                         start_service=getattr(args, 'start_service', False),
                         layout=getattr(args, 'layout', None))
    except (ValueError, OSError, RuntimeError) as error:
        print(f"gillete: {error}", file=sys.stderr)
        return 1
    return 0


def print_power_report(results, model_names):
    for model, info in results.items():
        print(f"{model_names[model]}:")
        if 'error' in info:
            print(f"  {info['error']}")
            continue
        if 'polling_hz' in info:
            print(f"  Polling rate:       {info['polling_hz']} Hz")
        if 'battery_percent' in info:
            charge = f" ({info['charging_status']})" if 'charging_status' in info else ''
            print(f"  Battery:            {info['battery_percent']}%{charge}")
        if 'idle_sleep_seconds' in info:
            sec = info['idle_sleep_seconds']
            print(f"  Idle sleep timeout: {sec} s ({sec / 60:.1f} min)")
        if 'low_power_percent' in info:
            active = ' [ACTIVE]' if info.get('low_power_active') else ''
            print(f"  Low-power mode at:  {info['low_power_percent']}%{active}")
        if 'battery_curve' in info:
            print(f"  Battery curve:      {info['battery_curve']}")
        if 'led_max_battery_brightness' in info and info['led_max_battery_brightness'] is not None:
            print(f"  LED max on battery: {info['led_max_battery_brightness']['percent']}%")
        if 'smart_illumination' in info:
            si = info['smart_illumination']
            print(f"  Smart illumination: {'on' if si['enabled'] else 'off'} ({si['mode']})")
        if 'time_to_dim' in info:
            td = info['time_to_dim']
            print(f"  Time to dim:        {'on' if td['enabled'] else 'off'} ({td['seconds']} s -> {td['dim_brightness']})")
        if info.get('chroma_brightness'):
            parts = [f"{k}={v['percent']}%" for k, v in info['chroma_brightness'].items()]
            print(f"  RGB brightness:     {', '.join(parts)}")
        if info.get('chroma_effects'):
            parts = [f"{k}={v['effect']}" + (f"({','.join(v['colors'])})" if v.get('colors') else '')
                     for k, v in info['chroma_effects'].items()]
            print(f"  RGB effects:        {', '.join(parts)}")
        if info.get('profile_polling'):
            parts = [f"{k}={v} Hz" for k, v in sorted(info['profile_polling'].items())]
            print(f"  Profile polling:    {', '.join(parts)}")
        if info.get('profile_sensitivity'):
            parts = [f"{k}={v}%" for k, v in sorted(info['profile_sensitivity'].items())]
            print(f"  Profile speed:      {', '.join(parts)}")
        if info.get('outcome'):
            print(f"  Outcome:            {info['outcome']}")
        for tip in info.get('recommendations') or ():
            print(f"  Tip: {tip}")


def print_extras_report(results, model_names):
    for model, info in results.items():
        print(f"{model_names[model]}:")
        if 'error' in info:
            print(f"  {info['error']}")
            continue
        if 'wheel_mode' in info:
            print(f"  Wheel mode:         {info['wheel_mode']}")
        if 'smart_reel_auto' in info:
            lvl = f" (level {info['smart_reel_level']})" if 'smart_reel_level' in info else ''
            print(f"  Smart-Reel auto:    {'on' if info['smart_reel_auto'] else 'off'}{lvl}")
        elif 'smart_reel_level' in info:
            print(f"  Smart-Reel level:   {info['smart_reel_level']}")
        if 'scroll_stage' in info:
            st = info['scroll_stage']
            print(f"  HyperScroll preset: {st['name']} (stage {st['stage']})")
        if 'scroll_stage_info' in info:
            stages = ', '.join(info['scroll_stage_info'].get('stages') or ())
            if stages:
                print(f"  Available presets:  {stages}")
        if 'scroll_acceleration' in info:
            lvl = f" (level {info['scroll_accel_level']})" if 'scroll_accel_level' in info else ''
            print(f"  Scroll accel:       {'on' if info['scroll_acceleration'] else 'off'}{lvl}")
        if 'scroll_browsing_mode' in info:
            print(f"  Browsing mode:      {'on' if info['scroll_browsing_mode'] else 'off'}")
        if 'smart_tracking' in info:
            print(f"  Smart Tracking:     {'on' if info['smart_tracking'] else 'off'}")
        if 'lift_off_distance' in info:
            print(f"  Lift-off distance:  {info['lift_off_distance']['distance']}")
        if info.get('outcome'):
            print(f"  Outcome:            {info['outcome']}")
        if info.get('unsupported'):
            print(f"  Unavailable:        {', '.join(sorted(info['unsupported']))}")


def owned_leases():
    """Mode leases the running service's live sessions hold; none if it is not running."""
    from .service import request
    try:
        status = asyncio.run(request('status'))
    except (OSError, RuntimeError, ValueError, asyncio.TimeoutError):
        return set()
    return set(status.get('owned_leases', []))


def list_interrupted():
    from .hardware import journal_directory
    from .journals import scan_interrupted
    entries = scan_interrupted(journal_directory(), owned_leases())
    if not entries:
        print("No interrupted recovery journals.")
    for entry in entries:
        print(f"{entry['path']}\n  {entry['kind']}, {entry['status']}\n  Next step: {entry['next_step']}")


if __name__ == "__main__":
    raise SystemExit(main())
