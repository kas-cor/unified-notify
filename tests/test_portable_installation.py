import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

import onboard


@pytest.mark.parametrize('named_transport', [False, True])
def test_copied_install_supplies_relocatable_cli_and_cron(tmp_path, named_transport):
    root = tmp_path / 'custom data root'
    source = Path(__file__).resolve().parents[1]
    transport = root / 'profiles/router' if named_transport else root
    producer = root / 'profiles/notes'
    plugin = transport / 'plugins/unified-notify'
    shutil.copytree(source, plugin, ignore=shutil.ignore_patterns('.*', 'tests', '__pycache__'))
    for home in (root, transport, producer):
        home.mkdir(parents=True, exist_ok=True)
        (home / 'config.yaml').write_text('{}')
    plan = [{'home': transport, 'native_plugin': True}, {'home': producer, 'native_plugin': False}]
    onboard.install_launchers(plan, transport)

    moved = tmp_path / 'installation moved'
    root.rename(moved)
    producer = moved / producer.relative_to(root)
    transport = moved / transport.relative_to(root)
    env = dict(os.environ, HOME=str(tmp_path), HERMES_HOME=str(producer), HERMES_SESSION_ID='local-note')
    env.pop('PYTHONPATH', None)
    queue = producer / 'scripts/unified_notify_queue.py'
    command = [sys.executable, '-S', str(queue)]  # Plain Python, without the Hermes package or venv dependencies.
    data = {'category': 'needs_owner', 'source': 'test', 'source_id': 'portable', 'title': 'test', 'body': 'test'}
    queued = subprocess.run([*command, 'enqueue', '--stdin'], cwd=tmp_path, env=env,
                            input=json.dumps(data), capture_output=True, text=True, check=True)
    notice = json.loads(queued.stdout)[0]
    status = subprocess.run([*command, 'status', notice['id']], cwd=tmp_path, env=env,
                            capture_output=True, text=True, check=True)
    assert json.loads(status.stdout)[0]['origin_profile'] == 'notes'
    assert (moved / 'data/unified-notify.sqlite3').is_file()
    assert not list(tmp_path.glob('.hermes*'))
    env['HERMES_HOME'] = str(transport)
    cron = transport / 'scripts/unified_notify_sender.py'
    result = subprocess.run([sys.executable, '-c',
                             'import runpy,sys; print(runpy.run_path(sys.argv[1])["_module"].__file__)', str(cron)],
                            cwd=tmp_path, env=env, capture_output=True, text=True, check=True)
    assert Path(result.stdout.strip()) == transport / 'plugins/unified-notify/sender.py'


def test_setup_does_not_replace_a_directory_installed_by_hermes(tmp_path, monkeypatch):
    home = tmp_path / 'profile'
    plugin = home / 'plugins/unified-notify'
    plugin.mkdir(parents=True)
    (plugin / 'plugin.yaml').write_text('name: unified-notify\n')
    backup = tmp_path / 'backup'
    backup.mkdir()
    monkeypatch.setattr(onboard, 'PROJECT', plugin)
    onboard.sync_native_plugin(home, 'default', True, backup,
                               config_reader=lambda _: {'plugins': {'enabled': ['unified-notify']}})
    assert (plugin / 'plugin.yaml').is_file()
    assert not plugin.is_symlink()
    assert not list(backup.iterdir())