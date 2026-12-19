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
    control.add_argument('action', choices=('status', 'enable', 'disable', 'pin', 'stop-actions', 'shutdown'))
    control.add_argument('--model', choices=('v2', 'v3'))
    control.add_argument('--profile', help='Profile ID, or automatic')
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
        elif args.command == 'daemon':
            import logging
            from .service import Daemon
            # journald (or the terminal) captures stderr under every launch path.
            logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                                format='%(levelname)s %(name)s: %(message)s')
            asyncio.run(Daemon(store, trace_controls=args.trace_controls).run())
        elif args.command == 'control':
            from .service import request
            model = MODELS[0 if args.model == 'v2' else 1] if args.model else None
            result = asyncio.run(request(args.action, model=model, profile=args.profile,
                                         config_path=store.path if args.config else None))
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
