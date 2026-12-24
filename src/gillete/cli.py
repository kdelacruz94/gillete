"""The `gillete` command. Each command is one function here; `power` and `extras` are in cli_hardware."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from . import build_identity, control_client
from .cli_hardware import add_extras, add_model, add_power, ask, chosen_model, profile_id
from .devices import discover
from .examples import example_profiles
from .macros import KeyLedger, MacroRunner, RecordingOutput
from .mapping_view import MODEL_NAMES
from .model import ConfigurationError
from .profile_transfer import visible
from .profiles import ProfileStore

PRODUCTS = (0xB4, 0xE8, 0xE7)
PRODUCT_IDS = ', '.join(f'{value:04x}' for value in PRODUCTS)
EXAMPLES = ('excel', 'vscode', 'herdr')
SWITCHES = ('inter-device-hypershift', 'notifications')


def product(text):
    """A supported USB product ID, written in hex as everywhere else."""
    if (value := int(text, 16)) not in PRODUCTS:
        raise argparse.ArgumentTypeError(f'invalid choice: {text} (choose from {PRODUCT_IDS})')
    return value


class ShowBuild(argparse.Action):
    """Like argparse's own version action, which breaks the line to fit the terminal."""
    def __call__(self, parser, namespace, values, option_string=None):
        print(build_identity())
        parser.exit()


def build_parser():
    parser = argparse.ArgumentParser(prog="gillete")
    parser.add_argument("--config", help="Alternate profiles.json path")
    parser.add_argument("--version", action=ShowBuild, nargs=0, help="Show which build this is and exit")
    parser.set_defaults(run=open_editor)  # No command opens the editor.
    commands = parser.add_subparsers(dest="command")

    def add(name, run, help):
        command = commands.add_parser(name, help=help)
        command.set_defaults(run=run)
        return command
    add("devices", show_devices, "Read-only connected-device discovery")
    battery = add('battery', show_battery, 'Show battery levels from the service without waking the mice')
    battery.add_argument('--json', action='store_true', help='Print just the battery data as JSON')
    add_power(commands)
    add_extras(commands)
    product_help = f'USB product ID in hex: {PRODUCT_IDS}'
    snapshot = add("snapshot", show_snapshot, "Read-only hardware metadata and binding snapshot")
    snapshot.add_argument("--product", required=True, type=product, metavar='ID', help=product_help)
    recover = add("recover", recover_mouse, "Explicitly restore a matching mouse from its recovery journal")
    recover.add_argument("--product", type=product, metavar='ID', help=product_help)
    recover.add_argument("journal", nargs="?")
    recover.add_argument("--list", action="store_true",
                         help="List interrupted recovery journals and their next step; restores nothing")
    add("validate", validate_profiles, "Validate local profiles without activating them")
    example = add("example", preview_example, "Preview a requested macro using simulated output")
    example.add_argument("name", choices=EXAMPLES)
    gui = add("gui", open_editor, "Open the native profile editor")
    gui.add_argument('--background', action='store_true', help='Start in the tray when available')
    gui.add_argument('--start-service', action='store_true', help='Also start the service, using saved startup mouse choices')
    gui.add_argument('--layout', choices=('a', 'classic'), help='Window layout: a (the redesigned window, the default) or classic; '
                     'also set by GILLETE_LAYOUT')
    daemon = add('daemon', run_service, 'Run the user service; startup mouse choices are off by default')
    daemon.add_argument('--trace-controls', action='store_true',
                        help='Expose bounded mouse-control edges in status for an isolated acceptance test')
    control = add('control', control_service, 'Control the user service')
    control.add_argument('action', choices=('status', 'enable', 'disable', 'pin', 'stop-actions', 'shutdown', *SWITCHES))
    add_model(control)
    control.add_argument('--profile', help='Profile name or ID, or automatic')
    control.add_argument('--state', choices=('on', 'off'), help='Toggle value for inter-device-hypershift or notifications')
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "recover":
        check_recover(parser, args)
    store = ProfileStore(Path(args.config) if args.config else None)
    try:
        return args.run(args, store) or 0
    except (ValueError, OSError, RuntimeError) as error:
        # It may quote a name from a file somebody else made.
        print('gillete: ' + '\n'.join(map(visible, str(error).split('\n'))), file=sys.stderr)
        return 1


def show_devices(args, store):
    print(json.dumps([d.json() for d in discover()], indent=2))


def show_battery(args, store):
    from .battery import summary
    levels = summary(ask('status', args, store))
    if args.json:
        print(json.dumps(levels))
    else:
        for model, level in levels.items():
            print(f"{MODEL_NAMES[model]} · {level['detail']}")


def run_service(args, store):
    from .service import Daemon
    from .service_log import start_logging
    start_logging()
    asyncio.run(Daemon(store, trace_controls=args.trace_controls).run())


def control_service(args, store):
    if args.action in SWITCHES:
        if args.state is None:
            raise ValueError(f'control {args.action} requires --state on or --state off')
        result = ask(args.action, args, store, settings={'enabled': args.state == 'on'})
    else:
        result = ask(args.action, args, store, model=chosen_model(args), profile=profile_id(args.profile, store))
        if args.action != 'status':
            result = result['devices']
    print(json.dumps(result, indent=2))


def connected(wanted):
    matches = [d for d in discover() if d.product_id == wanted]
    if len(matches) != 1:
        raise ConfigurationError("Connect exactly one receiver or cable of the requested model")
    return matches[0]


def show_snapshot(args, store):
    from .hid import snapshot_device
    print(json.dumps(snapshot_device(connected(args.product)), indent=2))


def check_recover(parser, args):
    if args.list and (args.product is not None or args.journal is not None):
        parser.error("recover --list takes no --product or journal; it restores nothing")
    if not args.list and (args.product is None or args.journal is None):
        parser.error("recover needs --product and a journal, or --list")


def recover_mouse(args, store):
    if args.list:
        list_interrupted()
        return
    from .recovery import restore
    result = restore(connected(args.product), Path(args.journal))
    print(result['status'])
    if newer := result.get('changed_since'):
        print(f'Left as they are, because they were changed after that write: {", ".join(newer)}. '
              'The same command once more puts these back, too.')


def owned_leases():
    """Mode leases the running service's live sessions hold; none if it is not running."""
    try:
        status = asyncio.run(control_client.request('status'))
    except (TimeoutError, OSError, RuntimeError, ValueError):
        return set()
    return set(status.get('owned_leases', []))


def list_interrupted():
    from .durable import journal_directory
    from .journals import scan_interrupted
    entries = scan_interrupted(journal_directory(), owned_leases())
    if not entries:
        print("No interrupted recovery journals.")
    for entry in entries:
        print(f"{entry['path']}\n  {entry['kind']}, {entry['status']}\n  Next step: {entry['next_step']}")


def validate_profiles(args, store):
    config = store.read()
    config.validate()
    print(f"Valid configuration: {len(config.profiles)} profiles, revision {config.revision}")


def preview_example(args, store):
    async def preview():
        output = RecordingOutput()
        runner = MacroRunner(KeyLedger(output))
        profile = example_profiles()[EXAMPLES.index(args.name)]
        await runner.start("preview", profile.common.normal["side_1"])
        await asyncio.gather(*runner.jobs.values())
        print(json.dumps({"simulated": True, "events": output.events}, indent=2))
    asyncio.run(preview())


def open_editor(args, store):
    from .gui_app import start
    return start(store, background=getattr(args, 'background', False),
                 start_service=getattr(args, 'start_service', False), layout=getattr(args, 'layout', None))


if __name__ == "__main__":
    raise SystemExit(main())
