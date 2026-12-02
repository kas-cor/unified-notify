#!/usr/bin/env python3
"""Install a local plugin directory and a regular cron launcher; never send or restart.
Site-specific configuration is supplied separately, never embedded in the source.
"""
import argparse
from datetime import datetime, timezone
import json

from pathlib import Path
import shutil
if __package__:
    from .onboard import PROJECT, PLUGIN_DIR, install_cron_launcher
    from .settings import shared_root
else:
    from onboard import PROJECT, PLUGIN_DIR, install_cron_launcher
    from settings import shared_root

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root-home', type=Path)
    parser.add_argument('--profile', required=True)
    parser.add_argument('--settings-file', type=Path)
    args = parser.parse_args()
    root = args.root_home.expanduser().resolve() if args.root_home else shared_root()
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    from hermes_cli.plugins_settings import save_plugin_settings
    if args.profile != 'default' and (Path(args.profile).name != args.profile or args.profile.startswith('.')):
        raise ValueError('invalid profile')
    home = root if args.profile == 'default' else root/'profiles'/args.profile
    if not home.is_dir():
        raise ValueError('profile does not exist')
    backup = home/'backups'/('unified-notify-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
    backup.mkdir(parents=True, mode=0o700)
    shutil.copy2(home/'config.yaml',backup/'config.yaml')
    (backup/'config.yaml').chmod(0o600)
    target = home / PLUGIN_DIR
    if not target.is_dir():
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() or target.is_symlink():
            raise ValueError('plugin path is not a directory')
        shutil.copytree(PROJECT, target, ignore=shutil.ignore_patterns('.git', '__pycache__', '.pytest_cache'))
    if args.settings_file:
        values = json.loads(args.settings_file.read_text())
        token = set_hermes_home_override(home)
        try:
            save_plugin_settings('unified-notify',PROJECT,values)
        finally:
            reset_hermes_home_override(token)
    install_cron_launcher(home/'scripts', plugin=target)
    print('Installed plugin directory and launcher; settings and enablement are profile-owned.')
    return 0

if __name__=='__main__':
    raise SystemExit(main())