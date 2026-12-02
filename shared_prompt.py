"""Pin one instruction source through Hermes' profile-relative skill discovery."""
import os

SKILL = 'unified-notify-usage'


def check_policy():
    from hermes_cli.managed_scope import load_managed_config

    managed = load_managed_config().get('skills') or {}
    if 'auto_load' in managed and SKILL not in (managed['auto_load'] or []):
        raise ValueError('Managed skills.auto_load must allow unified-notify-usage')


def ensure_shared_prompt(plan, plugin):
    from agent.skill_commands import build_auto_load_prompt
    from hermes_cli.config import atomic_config_write, read_user_config_raw

    skill_root = plugin / 'skills'
    if not (skill_root / SKILL / 'SKILL.md').is_file():
        raise ValueError('Installed Unified Notify skill is missing')
    for entry in plan:
        home = entry['home']
        path = home / 'config.yaml'
        config = read_user_config_raw(path)
        skills = config.setdefault('skills', {})
        relative = os.path.relpath(skill_root, home)
        dirs = [relative, *[d for d in (skills.get('external_dirs') or []) if d != relative]]
        names = list(dict.fromkeys([*(skills.get('auto_load') or []), SKILL]))
        if dirs != skills.get('external_dirs') or names != skills.get('auto_load'):
            skills.update(external_dirs=dirs, auto_load=names)
            atomic_config_write(path, config)

    for entry in plan:
        prompt, loaded, _ = build_auto_load_prompt(home_override=entry['home'])
        if (SKILL not in loaded or prompt.count('## Contacting the owner through Unified Notify') != 1
                or 'scripts/unified_notify_queue.py' not in prompt):
            raise RuntimeError('Shared instruction did not load for profile ' + entry['name'])
    print('shared instruction verified', len(plan), 'profiles', flush=True)