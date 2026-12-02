#!/usr/bin/env python3
"""One-site setup: preview by default; --apply installs and updates managed instructions.
No Telegram sends, credential discovery, data migration or Gateway restarts.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re

import shutil
import subprocess
import sys
import tempfile

PROJECT = Path(__file__).resolve().parent
PLUGIN_DIR = Path('plugins/unified-notify')
BEGIN = '<!-- unified-notify:begin -->'
END = '<!-- unified-notify:end -->'


SHARED_SKILL = 'unified-notify-usage'


def update_soul(text):
    if text.count(BEGIN) != text.count(END) or text.count(BEGIN)>1:
        raise ValueError('invalid managed instruction markers')
    if BEGIN in text:
        start=text.index(BEGIN);end=text.index(END)+len(END)
        if end<start:raise ValueError('invalid managed instruction marker order')
        text=text[:start]+text[end:]
    lines=text.splitlines(keepends=True)
    retained=[];skip=False
    for line in lines:
        if line.startswith('## '):
            lowered=line.casefold()
            skip=('единые уведомления' in lowered or 'единый канал уведомлений' in lowered)
        if not skip:retained.append(line)
    before=''.join(retained).rstrip()
    return before+'\n' if before else ''


def profiles_plan(root, config_reader):
    root=Path(root)
    homes=[('default',root)]
    profiles=root/'profiles'
    if profiles.exists():
        from hermes_constants import named_profile_is_live
        homes.extend((p.name,p) for p in sorted(profiles.iterdir())
                     if p.name != 'default'
                     if re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}',p.name)
                     and named_profile_is_live(p))
    result=[]
    for name,home in homes:
        if not (home/'config.yaml').is_file():continue
        if __package__:
            from .settings import plugin_enabled
        else:
            from settings import plugin_enabled
        enabled = plugin_enabled(config_reader(home)) and (home/PLUGIN_DIR).is_dir()
        result.append({'name':name,'home':home,'native_plugin':enabled})
    if sum(x['native_plugin'] for x in result)!=1:raise ValueError('expected exactly one enabled installed transport plugin')
    return result


def config_for(home):
    from hermes_constants import set_hermes_home_override,reset_hermes_home_override
    from hermes_cli.config import load_config_readonly
    token=set_hermes_home_override(home)
    try:return load_config_readonly() or {}
    finally:reset_hermes_home_override(token)


def atomic_text(path, text):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    mode=path.stat().st_mode & 0o777 if path.exists() else 0o600
    fd,name=tempfile.mkstemp(prefix='.unified-notify-',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as stream:
            if hasattr(os, 'fchmod'):
                os.fchmod(stream.fileno(),mode)
            stream.write(text);stream.flush();os.fsync(stream.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)


def run_cli(profile, args):
    from hermes_cli.chat_launch import hermes_command
    result=subprocess.run(hermes_command(['-p',profile,*args]),capture_output=True,text=True,timeout=120)
    if result.returncode:raise RuntimeError('Hermes CLI step failed for profile '+profile)


def sync_native_plugin(home, name, native_plugin, backup, *, cli_runner=run_cli, config_reader=config_for):
    home=Path(home);target=home/PLUGIN_DIR
    plugins=config_reader(home).get('plugins',{})
    if not native_plugin:
        # Producers use the shared CLI and auto-loaded instruction, not native hooks.
        if 'unified-notify' in plugins.get('enabled',[]):
            cli_runner(name,['plugins','disable','unified-notify'])
        if target.exists() or target.is_symlink():
            target.rename(Path(backup)/'previous-plugin')
        return
    if not target.is_dir():
        target.parent.mkdir(parents=True,exist_ok=True)
        if target.exists() or target.is_symlink():
            raise ValueError('transport plugin path is not a directory')
        shutil.copytree(PROJECT, target, ignore=shutil.ignore_patterns('.git', '__pycache__', '.pytest_cache'))
    if 'unified-notify' not in plugins.get('enabled',[]) or 'unified-notify' in plugins.get('disabled',[]):
        cli_runner(name,['plugins','enable','unified-notify'])


def install_launchers(plan, transport_home):
    plugin = transport_home / PLUGIN_DIR
    scripts = transport_home / 'scripts'
    install_cron_launcher(scripts, plugin=plugin)
    for entry in plan:
        scripts = entry['home'] / 'scripts'
        relative_cli = os.path.relpath(plugin / 'cli.py', scripts)
        launcher = (
            '# Managed by Unified Notify setup.\n'
            'from pathlib import Path\nimport runpy\nimport sys\n\n'
            'if __name__ == "__main__":\n'
            '    if len(sys.argv) < 2 or sys.argv[1] not in {"enqueue", "status", "--help", "-h"}:\n'
            '        raise SystemExit("Expected enqueue --stdin or status [ID]")\n'
            f'    cli = Path(__file__).resolve().parent / {relative_cli!r}\n'
            '    runpy.run_path(str(cli), run_name="__main__")\n'
        )
        atomic_text(scripts / 'unified_notify_queue.py', launcher)


def install_cron_launcher(scripts, filename='unified_notify_sender.py', *, plugin=PROJECT):
    if Path(filename).name != filename or not filename.endswith('.py'):
        raise ValueError('launcher must be a Python filename')
    atomic_text(Path(scripts) / filename, (plugin / 'cron_launcher.py').read_text(encoding='utf-8'))


def apply_plan(plan, base, root):
    from hermes_constants import set_hermes_home_override,reset_hermes_home_override
    from hermes_cli.plugins_settings import save_plugin_settings
    transport=next(x for x in plan if x['native_plugin'])
    jobs_path=transport['home']/'cron/jobs.json';data=json.loads(jobs_path.read_text()) if jobs_path.exists() else []
    jobs=data if isinstance(data,list) else data.get('jobs',[])
    matches=[j for j in jobs if j.get('name')=='unified-notify-tick' or j.get('script')=='unified_notify_sender.py']
    if len(matches)>1:raise RuntimeError('duplicate sender jobs; inspect manually')
    if __package__:
        from .shared_prompt import check_policy, ensure_shared_prompt
    else:
        from shared_prompt import check_policy, ensure_shared_prompt
    check_policy()
    backup=Path(root)/'backups'/('unified-notify-setup-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
    backup.mkdir(parents=True,mode=0o700)
    # Validate every document before the first modification.
    updates=[]
    for entry in plan:
        path=entry['home']/'SOUL.md';old=path.read_text(encoding='utf-8') if path.exists() else ''
        new=update_soul(old)
        updates.append((entry,path,old,new))

    for entry,path,old,new in updates:
        home=entry['home'];name=entry['name'];folder=backup/name;folder.mkdir(mode=0o700)
        shutil.copy2(home/'config.yaml',folder/'config.yaml');(folder/'config.yaml').chmod(0o600)
        if path.exists():shutil.copy2(path,folder/'SOUL.md')
        values=base if entry['native_plugin'] else {}
        token=set_hermes_home_override(home)
        try:save_plugin_settings('unified-notify',PROJECT,values)
        finally:reset_hermes_home_override(token)
        sync_native_plugin(home,name,entry['native_plugin'],folder)
        print('configured',name,'transport' if entry['native_plugin'] else 'CLI',flush=True)
    install_launchers(plan, transport['home'])
    ensure_shared_prompt(plan, transport['home'] / PLUGIN_DIR)
    for _,path,old,new in updates:
        if new!=old:atomic_text(path,new)
    if not matches:
        run_cli(transport['name'],['cron','create','* * * * *','--name','unified-notify-tick','--script','unified_notify_sender.py','--no-agent','--deliver','local'])
    elif matches[0].get('script')!='unified_notify_sender.py' or not matches[0].get('no_agent'):
        run_cli(transport['name'],['cron','edit',matches[0]['id'],'--script','unified_notify_sender.py','--no-agent'])
    print('backup',backup)
    print('Apply complete. No Gateway restart or Telegram test message was performed.')


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root-home',type=Path,help='Compatibility option; must match the active Hermes installation')

    parser.add_argument('--settings-file',type=Path)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args(argv)
    if __package__:
        from .settings import DEFAULTS,shared_root,validate
    else:
        from settings import DEFAULTS,shared_root,validate
    root = shared_root()
    if args.root_home and args.root_home.expanduser().resolve() != root:
        raise ValueError('select the desired installation with HERMES_HOME')
    plan=profiles_plan(root,config_for)
    transport=next(x for x in plan if x['native_plugin'])
    raw=config_for(transport['home']).get('plugins',{}).get('entries',{}).get('unified-notify',{}).get('settings',{})
    base={key:raw.get(key,default) for key,default in DEFAULTS.items()}
    if args.settings_file:base.update(json.loads(args.settings_file.read_text()))

    print(json.dumps({'profiles':[{'name':x['name'],'native_plugin':x['native_plugin']} for x in plan],'apply':args.apply},ensure_ascii=False,indent=2))
    unknown=set(base)-set(DEFAULTS)
    if unknown:raise ValueError('unsupported settings keys')
    try:
        validate(base, transport=True)
    except ValueError as exc:
        print('Configure the transport plugin once (channel_id, owner_user_id), '
              'or pass --settings-file with local non-secret settings. '+str(exc),file=sys.stderr)
        return 2
    if args.apply:apply_plan(plan,base,root)
    else:print('Preview only; use --apply after reviewing this plan.')
    return 0


if __name__=='__main__':
    try:raise SystemExit(main())
    except Exception as exc:
        print('Setup failed: '+type(exc).__name__,file=sys.stderr)
        raise SystemExit(1)
