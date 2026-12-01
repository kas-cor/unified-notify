#!/usr/bin/env python3
"""Cron-owned reply delivery via Hermes canonical Bot Chat authority; no LLM fallback."""
from __future__ import annotations
import importlib.util
from datetime import datetime
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

if __package__:
    from . import store, settings
else:
    import store, settings
ROOT = settings.load()['root_home']


class NativeTransport:
    def __init__(self):
        # Script jobs run outside the checkout; use this install's native authority client.
        checkout=str(ROOT/'hermes-agent')
        if checkout not in sys.path:
            sys.path.insert(0,checkout)
        from tools import bot_live_delivery
        self.api=bot_live_delivery
    def read(self,home,delivery_id):
        return self.api.read_delivery_result(home,delivery_id)
    def owner(self,home):
        return self.api.find_canonical_live_owner(home)
    def send(self,home,owner,message,delivery_id):
        return self.api.deliver_to_live_owner(home,owner,message,delivery_id=delivery_id,notification_category='result')
    def is_predial(self,exc):
        return isinstance(exc,self.api.PreDialError)


class SessionTransport:
    """Use the supported CLI, confirming admission from the exact session transcript."""
    @staticmethod
    def _transcript_has_message(home, profile, session, message, created_at):
        try:
            cutoff=datetime.fromisoformat(str(created_at).replace('Z','+00:00')).timestamp()
            db=Path(home)/'state.db'
            conn=sqlite3.connect(f'file:{db}?mode=ro',uri=True,timeout=1)
            try:
                row=conn.execute('''SELECT 1 FROM messages m JOIN sessions s ON s.id=m.session_id
                    WHERE m.session_id=? AND s.profile_name=? AND m.role='user'
                    AND m.content=? AND m.timestamp>=? LIMIT 1''',
                    (session,profile,message,cutoff)).fetchone()
                return row is not None
            finally:
                conn.close()
        except (OSError,ValueError,sqlite3.Error):
            return False

    def send(self, home, profile, session, message, created_at):
        store.validate_session(session)
        env = dict(os.environ, HERMES_HOME=str(home))
        for key in tuple(env):
            if key.startswith('HERMES_SESSION_') or key == 'HERMES_UI_SESSION_ID':
                env.pop(key, None)
        try:
            result = subprocess.run(
                ['hermes', 'chat', '--resume', session, '--query-file', '-', '-Q'],
                input=message, text=True, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, env=env, timeout=90, check=False)
        except subprocess.TimeoutExpired:
            # A timed-out CLI may already have committed the user turn; inspect only the exact
            # profile/session and payload. If absent, keep the reply unknown and never replay it.
            return self._transcript_has_message(home,profile,session,message,created_at)
        ids = re.findall(r'^session_id:\s*(\S+)\s*$', result.stderr, re.MULTILINE)
        return (result.returncode == 0 and ids == [session]
                and self._transcript_has_message(home,profile,session,message,created_at))


def destination(profile):
    store.validate_profile(profile)
    home=ROOT if profile=='default' else ROOT/'profiles'/profile
    if not home.is_dir():
        raise ValueError('origin profile no longer exists')
    return home


def receipt_status(row,home,receipt):
    if not isinstance(receipt,dict):
        return 'unknown'
    if (receipt.get('delivery_id') or receipt.get('id'))!=row['delivery_id']:
        return 'unknown'
    if receipt.get('message')!=row['message']:
        return 'unknown'
    receipt_home=receipt.get('profile_home') or (receipt.get('owner') or {}).get('profile_home')
    if receipt_home and Path(receipt_home).resolve()!=home.resolve():
        return 'unknown'
    return {'queued':'accepted','claimed':'accepted','settled':'delivered',
            'failed':'failed','cancelled':'failed','ambiguous':'unknown'}.get(receipt.get('status'),'unknown')


def dispatch_replies(db_path=store.DEFAULT_DB,*,transport=None,session_transport=None,limit=10):
    transport=transport or NativeTransport()
    session_transport=session_transport or SessionTransport()
    result={key:0 for key in ('accepted','delivered','failed','unknown','pending')}
    # Reconcile session turns against the exact target transcript before touching legacy receipts.
    existing = store.reply_rows(db_path,('accepted','unknown'))
    for row in (r for r in existing if r.get('origin_session')):
        try:
            home=destination(row['origin_profile'])
            present=SessionTransport._transcript_has_message(
                home,row['origin_profile'],row['origin_session'],row['message'],row['created_at'])
        except Exception:
            present=False
        if present and store.reconcile_reply(row['id'],'delivered',db_path):
            result['delivered']+=1
    # Bot Chat receipts cannot prove delivery to a different originating session.
    # Filter session rows before limiting so they cannot starve legacy reconciliation.
    legacy_rows=[r for r in existing if not r.get('origin_session')][:100]
    for row in legacy_rows:
        try:
            home=destination(row['origin_profile'])
            receipt=transport.read(home,row['delivery_id'])
            if receipt is not None:
                status=receipt_status(row,home,receipt)
                store.reconcile_reply(row['id'],status,db_path)
                result[status]+=1
        except Exception:
            continue
    for _ in range(max(0,min(limit,10))):
        row=store.claim_reply(db_path)
        if row is None:
            break
        if row.get('origin_session'):
            try:
                home=destination(row['origin_profile'])
            except (ValueError, OSError) as exc:
                store.finish_reply(row,'pending',db_path,error='pre-dispatch: '+type(exc).__name__)
                result['pending']+=1
                continue
            try:
                confirmed=session_transport.send(home,row['origin_profile'],row['origin_session'],
                                                  row['message'],row['created_at'])
            except Exception as exc:
                store.finish_reply(row,'unknown',db_path,error='session dispatch: '+type(exc).__name__)
                result['unknown']+=1
                continue
            status='delivered' if confirmed else 'unknown'
            store.finish_reply(row,status,db_path,error=None if confirmed else 'session dispatch unconfirmed')
            result[status]+=1
            continue
        try:
            home=destination(row['origin_profile'])
            receipt=transport.read(home,row['delivery_id'])
            if receipt is not None:
                status=receipt_status(row,home,receipt)
                store.finish_reply(row,status,db_path)
                result[status]+=1
                continue
            owner=transport.owner(home)
            if owner is None:
                raise ConnectionError('authority not ready')
        except Exception as exc:
            store.finish_reply(row,'pending',db_path,error='pre-dispatch: '+type(exc).__name__)
            result['pending']+=1
            continue
        try:
            receipt=transport.send(home,owner,row['message'],row['delivery_id'])
        except Exception as exc:
            # Only the native transport's explicit pre-dial refusal proves non-admission.
            if getattr(transport,'is_predial',lambda e:False)(exc):
                status='pending'
            else:
                try:
                    receipt=transport.read(home,row['delivery_id'])
                except Exception:
                    receipt=None
                status=receipt_status(row,home,receipt) if receipt is not None else 'unknown'
            store.finish_reply(row,status,db_path,error='dispatch: '+type(exc).__name__)
        else:
            status=receipt_status(row,home,receipt)
            store.finish_reply(row,status,db_path)
        result[status]+=1
    return result
