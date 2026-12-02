import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
MODULE=ROOT/'dispatcher.py'
def load(path,name):
    spec=importlib.util.spec_from_file_location(name,path)
    assert spec is not None and spec.loader is not None
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m

class ReplyDispatchTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(MODULE.exists(),'reply dispatcher missing')
        self.m=load(MODULE,'reply_dispatch_test')
        self.store=load(ROOT/'store.py','store_dispatch_test')
        self.tmp=tempfile.TemporaryDirectory(dir=ROOT);self.addCleanup(self.tmp.cleanup)
        self.m.ROOT=Path(self.tmp.name)
        (self.m.ROOT/'profiles/finance').mkdir(parents=True)
        self.db=Path(self.tmp.name)/'notify.db'
        n=self.store.enqueue('finance',dict(category='needs_owner',source='test',source_id='1',title='Вопрос',body='Исходный текст'),self.db)
        item=self.store.claim_notification(self.db)
        self.store.finish_notification(item,'delivered',self.db,message_id=1,chat_id='-1')
        self.reply=self.store.receive_reply(n['id'],'Разрешаю',sender_id='42',chat_id='-1',message_id='2',allowed_user_id='42',allowed_chat_id='-1',db_path=self.db)

    def test_admission_then_settlement_without_second_send(self):
        class Transport:
            def __init__(self):self.receipt=None;self.calls=[]
            def read(self,home,id):return self.receipt
            def owner(self,home):return {'profile_home':str(home)}
            def send(self,home,owner,message,id):
                self.calls.append((str(home),message,id));self.receipt={'delivery_id':id,'message':message,'status':'queued','profile_home':str(home)};return self.receipt
        t=Transport()
        result=self.m.dispatch_replies(self.db,transport=t)
        self.assertEqual(result['accepted'],1)
        self.assertEqual(self.store.reply_rows(self.db)[0]['status'],'accepted')
        self.assertIn('Исходный текст',t.calls[0][1]);self.assertIn('Разрешаю',t.calls[0][1])
        self.assertTrue(t.calls[0][0].endswith('/profiles/finance'))
        assert t.receipt is not None
        t.receipt['status']='settled'
        self.m.dispatch_replies(self.db,transport=t)
        self.assertEqual(self.store.reply_rows(self.db)[0]['status'],'delivered')
        self.assertEqual(len(t.calls),1)

    def test_lost_ack_is_held_not_resent(self):
        class Transport:
            def __init__(self):self.calls=0
            def read(self,home,id):return None
            def owner(self,home):return {'profile_home':str(home)}
            def send(self,*args):self.calls+=1;raise TimeoutError('ack lost')
        t=Transport();self.m.dispatch_replies(self.db,transport=t);self.m.dispatch_replies(self.db,transport=t)
        self.assertEqual(self.store.reply_rows(self.db)[0]['status'],'unknown')
        self.assertEqual(t.calls,1)

    def test_owner_unavailable_keeps_pending(self):
        class Transport:
            def read(self,*args):return None
            def owner(self,*args):return None
            def send(self,*args):raise AssertionError('must not send')
        self.m.dispatch_replies(self.db,transport=Transport())
        self.assertEqual(self.store.reply_rows(self.db)[0]['status'],'pending')

    def test_session_reply_goes_to_exact_session_not_bot_chat(self):
        with self.store.database(self.db) as conn:
            conn.execute('UPDATE notifications SET origin_session=?', ('desktop-session-123',))
        class Transport:
            def read(self,*args): raise AssertionError('must not read Bot Chat receipt')
            def owner(self,*args): raise AssertionError('must not select Bot Chat')
            def send(self,*args): raise AssertionError('must not send')
        class Session:
            def __init__(self): self.calls=[]
            def send(self,home,profile,session,message,created_at):
                self.calls.append((home,profile,session,message,created_at)); return True
        session=Session()
        result = self.m.dispatch_replies(self.db,transport=Transport(),session_transport=session)
        self.assertEqual(result['delivered'],1)
        reply = self.store.reply_rows(self.db)[0]
        self.assertEqual(reply['status'],'delivered')
        self.assertEqual(reply['origin_session'],'desktop-session-123')
        self.assertEqual(session.calls[0][0],self.m.ROOT/'profiles/finance')
        self.assertEqual(session.calls[0][1],'finance')
        self.assertEqual(session.calls[0][2],'desktop-session-123')

    def test_session_ambiguous_outcome_never_retried(self):
        with self.store.database(self.db) as conn:
            conn.execute('UPDATE notifications SET origin_session=?', ('desktop-session-123',))
        class Session:
            def __init__(self): self.calls=0
            def send(self,*args): self.calls+=1; raise TimeoutError()
        session=Session()
        self.m.dispatch_replies(self.db,transport=object(),session_transport=session)
        self.m.dispatch_replies(self.db,transport=object(),session_transport=session)
        self.assertEqual(self.store.reply_rows(self.db)[0]['status'],'unknown')
        self.assertEqual(session.calls,1)

    def test_session_cli_uses_stdin_and_verifies_exact_session(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        self.m.SessionTransport._transcript_has_message=staticmethod(lambda *a:True)
        with patch.object(self.m.subprocess,'run',return_value=SimpleNamespace(returncode=0,stderr='session_id: wanted\n')) as run:
            self.assertTrue(self.m.SessionTransport().send(self.m.ROOT/'profiles/finance','finance','wanted','hello $(unsafe)','2026-01-01T00:00:00+00:00'))
        self.assertEqual(run.call_args.args[0][-8:],['-p','finance','chat','--resume','wanted','--query-file','-','-Q'])
        self.assertEqual(run.call_args.kwargs['input'],'hello $(unsafe)')
        self.assertEqual(run.call_args.kwargs['env']['HERMES_HOME'],str(self.m.ROOT/'profiles/finance'))
        with patch.object(self.m.subprocess,'run',return_value=SimpleNamespace(returncode=0,stderr='session_id: different\n')):
            self.assertFalse(self.m.SessionTransport().send(self.m.ROOT/'profiles/finance','finance','wanted','hi','2026-01-01T00:00:00+00:00'))

    def test_timeout_reconciles_only_exact_target_transcript_message(self):
        import sqlite3
        from unittest.mock import patch
        home=self.m.ROOT/'profiles/finance'; home.mkdir(parents=True,exist_ok=True)
        db=home/'state.db'
        with sqlite3.connect(db) as conn:
            conn.executescript('CREATE TABLE sessions(id TEXT PRIMARY KEY,profile_name TEXT); CREATE TABLE messages(session_id TEXT,role TEXT,content TEXT,timestamp REAL);')
            conn.execute('INSERT INTO sessions VALUES(?,?)',('desktop-session-123','finance'))
            conn.execute('INSERT INTO messages VALUES(?,?,?,?)',('desktop-session-123','user','exact reply',2000000000))
            conn.execute('INSERT INTO messages VALUES(?,?,?,?)',('other-session','user','exact reply',2000000000))
        obj=self.m.SessionTransport()
        with patch.object(self.m.subprocess,'run',side_effect=self.m.subprocess.TimeoutExpired('hermes',90)):
            self.assertTrue(obj.send(home,'finance','desktop-session-123','exact reply','2033-05-18T03:33:20+00:00'))
            self.assertFalse(obj.send(home,'finance','desktop-session-123','different reply','2033-05-18T03:33:20+00:00'))
            self.assertFalse(obj.send(home,'other-profile','desktop-session-123','exact reply','2033-05-18T03:33:20+00:00'))

    def test_unknown_session_reply_reconciles_from_exact_profile_transcript(self):
        import sqlite3, time
        with self.store.database(self.db) as conn:
            conn.execute('UPDATE notifications SET origin_session=?', ('desktop-session-123',))
        reply=self.store.reply_rows(self.db)[0]
        self.store.finish_reply(self.store.claim_reply(self.db),'unknown',self.db,error='session dispatch: TimeoutExpired')
        home=self.m.ROOT/'profiles/finance'; hermes_db=home/'state.db'
        with sqlite3.connect(hermes_db) as conn:
            conn.executescript('CREATE TABLE sessions(id TEXT PRIMARY KEY,profile_name TEXT); CREATE TABLE messages(session_id TEXT,role TEXT,content TEXT,timestamp REAL);')
            conn.execute('INSERT INTO sessions VALUES(?,?)',('desktop-session-123','finance'))
            conn.execute('INSERT INTO messages VALUES(?,?,?,?)',('desktop-session-123','user',reply['message'],time.time()+1))
        class NeverBot:
            def read(self,*a): raise AssertionError('must not inspect Bot Chat receipts')
            def owner(self,*a): raise AssertionError('must not select Bot Chat')
            def send(self,*a): raise AssertionError('must not send to Bot Chat')
        result=self.m.dispatch_replies(self.db,transport=NeverBot())
        saved=self.store.reply_rows(self.db)[0]
        self.assertEqual(result['delivered'],1)
        self.assertEqual(saved['status'],'delivered')
        self.assertIsNone(saved['last_error'])

if __name__=='__main__':unittest.main()