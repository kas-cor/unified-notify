#!/usr/bin/env python3
"""Installed regular cron launcher; implementation belongs to the plugin."""
import runpy
import sys
from pathlib import Path

# The scheduler requires a regular file in this profile's scripts directory.
_plugin = Path(__file__).resolve().parent.parent / 'plugins' / 'unified-notify'
_bridge = runpy.run_path(str(_plugin / 'compat.py'))
_module = _bridge['export']('sender', globals())
if __name__ == '__main__':
    try:
        raise SystemExit(_module.main())
    except Exception as exc:
        print('unified-notify: '+type(exc).__name__, file=sys.stderr)
        raise SystemExit(1)
