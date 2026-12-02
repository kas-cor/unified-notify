#!/usr/bin/env python3
"""unified-notify enqueue/status/tick/setup. Credentials are never accepted in argv."""
import argparse
import sys
from pathlib import Path


def add_arguments(parser):
    parser.add_argument('arguments', nargs=argparse.REMAINDER,
                        metavar='{enqueue,status,check,tick,setup} ...')


def native_main(args):
    return guarded_main(args.arguments or ['--help'])


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv in (['--help'], ['-h']):
        print('Usage: cli.py {enqueue --stdin | status [ID] | check | tick | setup [--apply]}')
        print('setup previews all profile changes; --apply installs settings and managed instructions.')
        return 0
    if argv == ['check']:
        import json
        if __package__:
            from .onboard import profiles_plan, config_for
            from .diagnostics import telegram_status
            from .settings import shared_root
        else:
            from onboard import profiles_plan, config_for
            from diagnostics import telegram_status
            from settings import shared_root
        plan = profiles_plan(shared_root(), config_for)
        transport = next(entry for entry in plan if entry['native_plugin'])
        result = telegram_status(transport['home'])
        result['profile'] = transport['name']
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result['status'] == 'connected' else 1
    if argv[:1] == ['setup']:
        if __package__:
            from .onboard import main as setup_main
        else:
            from onboard import main as setup_main
        return setup_main(argv[1:])
    kind = 'sender' if argv == ['tick'] else 'store'
    if __package__:
        from importlib import import_module
        module = import_module('.' + kind, __package__)
    else:
        from compat import export
        module = export(kind, {})
    return module.main() if kind == 'sender' else module.main(argv)


def guarded_main(argv=None):
    try:
        return main(argv)
    except Exception as exc:
        print('unified-notify: '+type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(guarded_main())