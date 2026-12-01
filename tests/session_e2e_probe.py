"""Isolated end-to-end probe: real Hermes gateway, fake model and Telegram receipt.

Run on the verification PC with the Hermes checkout and this project on PYTHONPATH.
No real Telegram, production profile, or production notification database is used.
"""
import asyncio
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from tests.gateway.fixtures.local_recovery_probe import Model, daemon, rpc, websocket


def main():
    root = Path(os.environ['HERMES_TEST_CHECKOUT']).resolve()
    project = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix='notify-e2e-') as temp:
        base = Path(temp)
        home = base / 'user' / '.hermes'
        home.mkdir(parents=True, mode=0o700)
        peer = ThreadingHTTPServer(('127.0.0.1', 0), Model)
        peer.requests = []
        peer.blocked, peer.release = threading.Event(), threading.Event()
        thread = threading.Thread(target=peer.serve_forever, daemon=True)
        thread.start()
        url = f'http://127.0.0.1:{peer.server_port}/v1'
        (home / 'config.yaml').write_text(json.dumps({
            'gateway': {'multiplex_profiles': False},
            'model': {'provider': 'custom', 'default': 'local-test', 'base_url': url},
            'auxiliary': {'title_generation': {'enabled': False}},
            'platform_toolsets': {'cli': []},
        }))
        env = {k: os.environ[k] for k in ('PATH', 'LANG', 'TZ') if k in os.environ}
        env.update(HOME=str(home.parent), USERPROFILE=str(home.parent), HERMES_HOME=str(home),
                   PYTHONPATH=str(root) + os.pathsep + str(project),
                   OPENAI_API_KEY='loopback-only', OPENAI_BASE_URL=url,
                   PYTHONUNBUFFERED='1', HERMES_MANAGED_DIR=str(base / 'managed'))
        os.environ.clear()
        os.environ.update(env)
        import store
        import dispatcher
        dispatcher.ROOT = home
        db = home / 'data' / 'unified-notify.sqlite3'

        async def run(desc):
            async with websocket(home, desc) as ws:
                async def create(rid):
                    response = await rpc(ws, 'session.create', request_id=rid, source='cli',
                                         model='local-test', provider='custom', base_url=url,
                                         toolsets=[], cwd=str(base), ignore_rules=True)
                    if 'result' not in response:
                        raise AssertionError(('create', response))
                    return response['result']['stored_session_id']
                target = await create('fixture-target')
                other = await create('fixture-other')
                assert target != other
                payload = dict(category='needs_owner', source='test', source_id='e2e',
                               title='test', body='synthetic question')
                producer_env = dict(env, HERMES_SESSION_ID=target)
                enqueued = await asyncio.to_thread(subprocess.run,
                    [sys.executable, str(project / 'cli.py'), 'enqueue', '--stdin'],
                    input=json.dumps(payload), text=True, capture_output=True, env=producer_env, check=True)
                notice = json.loads(enqueued.stdout)[0]
                assert store.get_notification(notice['id'], db)['origin_session'] == target
                store.finish_notification(store.claim_notification(db), 'delivered', db, message_id=123, chat_id='-1')
                reply = store.receive_reply(notice['id'], 'synthetic answer', sender_id='42', chat_id='-1',
                    message_id='124', allowed_user_id='42', allowed_chat_id='-1', db_path=db)
                class NoBotChat:
                    def read(self, *a): raise AssertionError('Bot Chat route used')
                    def owner(self, *a): raise AssertionError('Bot Chat route used')
                    def send(self, *a): raise AssertionError('Bot Chat route used')
                result = await asyncio.to_thread(dispatcher.dispatch_replies, db, transport=NoBotChat())
                print('dispatch_counts=' + json.dumps(result, sort_keys=True), flush=True)
                rows = store.reply_rows(db)
                print('reply_status=' + rows[0]['status'], flush=True)
                assert result['delivered'] == 1, rows[0]['last_error']
                assert rows[0]['id'] == reply['id'] and rows[0]['status'] == 'delivered'
                resumed = await rpc(ws, 'session.resume', session_id=target)
                assert 'result' in resumed, resumed
                history = await rpc(ws, 'session.history', session_id=target)
                assert 'result' in history, history
                rendered = json.dumps(history['result'], ensure_ascii=False)
                assert 'synthetic answer' in rendered
                other_resume = await rpc(ws, 'session.resume', session_id=other)
                assert 'result' in other_resume
                other_history = await rpc(ws, 'session.history', session_id=other)
                assert 'synthetic answer' not in json.dumps(other_history, ensure_ascii=False)
                print('target_session=verified other_session=clean', flush=True)
        try:
            with daemon(root, home, env, barrier=False) as (_, desc):
                asyncio.run(run(desc))
        finally:
            peer.shutdown()
            peer.server_close()
            thread.join(timeout=5)


if __name__ == '__main__':
    main()
