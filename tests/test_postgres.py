"""PostgreSQL-specific tests: concurrency, signing races, audit integrity, migration,
application restart and database restart.

Skipped unless FELTUS_TEST_DATABASE_URL points at a THROWAWAY database. The database
restart test also needs FELTUS_TEST_DOCKER_CONTAINER (the local test container's name).
Uses only generated test data: no real client records, credentials or signing keys.
"""
import datetime as dt
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import test_workspace as tw
from test_workspace import call, login, CLIENT_EMAIL, OWNER_EMAIL, CLIENT_PW, OWNER_PW, SENT, ROOT

PG = bool(tw.PG_URL)
CONTAINER = os.getenv('FELTUS_TEST_DOCKER_CONTAINER', '')
if PG:
    import psycopg
    import storage
    import server
    import agreement

V8_TABLES = ('agreement_v8', 'agreement_reviews_v8', 'agreement_codes_v8', 'agreement_signatures_v8',
             'agreement_client_preview_v8', 'agreement_final_v8', 'agreement_events_v8', 'agreement_delivery_v8')


def parallel(n, fn):
    """Run fn(i) in n threads released at the same moment; return results in order."""
    barrier = threading.Barrier(n)
    results = [None] * n

    def run(i):
        barrier.wait()
        try:
            results[i] = fn(i)
        except Exception as exc:  # surface errors as results
            results[i] = exc
    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    return results


def reset_agreement():
    with server.db() as c:
        for table in V8_TABLES:
            c.execute(f'DELETE FROM {table}')


def wait_for_db(timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with psycopg.connect(tw.PG_URL, connect_timeout=2) as conn:
                conn.execute('SELECT 1')
            return True
        except psycopg.OperationalError:
            time.sleep(1)
    return False


@unittest.skipUnless(PG, 'set FELTUS_TEST_DATABASE_URL to run PostgreSQL tests')
class PostgresSchema(unittest.TestCase):
    def test_schema_is_idempotent_and_safe_for_simultaneous_cold_starts(self):
        results = parallel(8, lambda i: storage.apply_schema(tw.PG_URL))
        self.assertTrue(all(r is None for r in results), results)
        with server.db() as c:
            tables = {r[0] for r in c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public'")}
            self.assertTrue(set(V8_TABLES) | {'sessions', 'login_failures', 'private_documents', 'messages', 'state'} <= tables)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM state').fetchone()[0], 1)

    def test_bytea_roundtrip_returns_bytes(self):
        with server.db() as c:
            row = c.execute("SELECT content FROM private_documents WHERE name='agreement.pdf'").fetchone()
        self.assertIsInstance(row[0], bytes)
        self.assertEqual(row[0], tw.DOCS['agreement.pdf'])

    def test_cold_start_import_does_not_wait_on_database(self):
        env = dict(os.environ, DATABASE_URL='postgresql://u:p@127.0.0.1:1/x?sslmode=disable', PYTHONPATH=str(ROOT))
        started = time.time()
        run = subprocess.run([sys.executable, '-c', 'import server; print(callable(server.app))'],
                             capture_output=True, text=True, cwd=str(ROOT), env=env, timeout=120)
        self.assertEqual(run.stdout.strip(), 'True', run.stderr)
        self.assertLess(time.time() - started, 8)  # previously 4 x 10 s connection timeouts
        self.assertNotIn('Private document load failed', run.stdout + run.stderr)

    def test_weak_sslmode_refused_for_remote_hosts(self):
        with self.assertRaises(RuntimeError):
            storage.connect_kwargs('postgresql://u:p@db.example.com/x?sslmode=disable')
        self.assertEqual(storage.connect_kwargs('postgresql://u:p@db.example.com/x')['sslmode'], 'require')
        self.assertNotIn('sslmode', storage.connect_kwargs('postgresql://u:p@db.example.com/x?sslmode=verify-full'))


@unittest.skipUnless(PG, 'set FELTUS_TEST_DATABASE_URL to run PostgreSQL tests')
class PostgresConcurrency(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tw.clear_failures()
        cls.owner = login(OWNER_EMAIL, OWNER_PW)[1]
        cls.client = login(CLIENT_EMAIL, CLIENT_PW)[1]

    def test_concurrent_chat_messages_all_saved_in_order(self):
        before = len(call('GET', '/api/messages', cookie=self.owner).json()['messages'])
        results = parallel(24, lambda i: call('POST', '/api/messages', {'text': f'concurrent {i}'},
                                               cookie=self.owner if i % 2 else self.client).status)
        self.assertEqual(results, [200] * 24)
        with server.db() as c:
            rows = c.execute("SELECT id, role, time, text FROM messages WHERE text LIKE 'concurrent %' ORDER BY id").fetchall()
        self.assertEqual(len(rows), 24)
        self.assertEqual(sorted(r[3] for r in rows), sorted(f'concurrent {i}' for i in range(24)))
        times = [r[2] for r in rows]
        self.assertEqual(times, sorted(times))  # id order == time order (writes are serialised)
        shown = call('GET', '/api/messages', cookie=self.client).json()['messages']
        self.assertEqual(len(shown), before + 24)
        self.assertEqual([m['text'] for m in shown[-24:]], [r[3] for r in rows])
        for r in rows:
            self.assertEqual(r[1], 'owner' if int(r[3].split()[1]) % 2 else 'client')
        with server.db() as c:  # every alert sent exactly once, none duplicated by competing instances
            alerts = c.execute('SELECT status, attempts FROM message_alerts WHERE message_id IN (%s)' % ','.join(str(r[0]) for r in rows)).fetchall()
        self.assertEqual(alerts, [('sent', 1)] * 24)

    def test_concurrent_checklist_updates_are_not_lost(self):
        keys = [f'{w}-client-{j}' for w in range(3) for j in range(3)] + [f'{w}-owner-{j}' for w in range(3) for j in range(3)]
        results = parallel(len(keys), lambda i: call('POST', '/api/state', {'check': keys[i], 'value': True},
                                                      cookie=self.client if 'client' in keys[i] else self.owner).status)
        self.assertEqual(results, [200] * len(keys))
        checks = call('GET', '/api/state', cookie=self.owner).json()['state']['checks']
        self.assertTrue(all(checks.get(k) is True for k in keys), [k for k in keys if not checks.get(k)])

    def test_concurrent_logins_create_independent_sessions(self):
        tw.clear_failures()
        tokens = parallel(10, lambda i: login(OWNER_EMAIL if i % 2 else CLIENT_EMAIL, OWNER_PW if i % 2 else CLIENT_PW)[1])
        self.assertEqual(len(set(tokens)), 10)
        roles = parallel(10, lambda i: call('GET', '/api/state', cookie=tokens[i]).json()['role'])
        self.assertEqual(roles, ['owner' if i % 2 else 'client' for i in range(10)])


@unittest.skipUnless(PG, 'set FELTUS_TEST_DATABASE_URL to run PostgreSQL tests')
class PostgresSigningRaces(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tw.clear_failures()
        cls.owner = login(OWNER_EMAIL, OWNER_PW)[1]
        cls.client = login(CLIENT_EMAIL, CLIENT_PW)[1]

    def setUp(self):
        reset_agreement()
        SENT.clear()

    def tearDown(self):
        reset_agreement()

    def codes_sent(self, email):
        return [re.search(r'code is (\d{6})', s['text']).group(1) for s in SENT
                if s['to'] == email and 'verification code' in s['subject']]

    def review(self, who):
        sha = call('GET', '/api/agreement', cookie=who).json()['doc_sha']
        self.assertEqual(call('POST', '/api/agreement/reviewed', {'doc_sha': sha, 'confirmed': True}, cookie=who).status, 200)
        return sha

    def request_code(self, who, role, password, sha):
        return call('POST', '/api/agreement/request-code',
                    {'doc_sha': sha, 'name': agreement.NAMES[role], 'consent': True, 'password': password}, cookie=who)

    def allow_new_code(self, role):
        with server.db() as c:  # skip the one-minute resend wait
            c.execute('UPDATE agreement_codes_v8 SET created_utc=? WHERE role=?', ('2000-01-01T00:00:00+00:00', role))

    def audit(self):
        with server.db() as c:
            valid = agreement.audit_valid(c)
            events = c.execute('SELECT id, event, prev_hmac, event_hmac FROM agreement_events_v8 ORDER BY id').fetchall()
        for prev, cur in zip(events, events[1:]):
            self.assertEqual(cur[2], prev[3])  # unbroken hash chain, no forks
        self.assertEqual(events[0][2], 'GENESIS')
        return valid, [e[1] for e in events]

    def test_concurrent_prepare_only_one_wins(self):
        results = parallel(6, lambda i: call('POST', '/api/agreement/prepare', {'address': f'{i} Main St, Austin TX'}, cookie=self.client).status)
        self.assertEqual(sorted(results), [200] + [400] * 5)
        with server.db() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM agreement_v8').fetchone()[0], 1)
        valid, events = self.audit()
        self.assertTrue(valid)
        self.assertEqual(events, ['agreement_prepared'])

    def test_concurrent_code_requests_send_one_code(self):
        call('POST', '/api/agreement/prepare', {'address': '100 Main St, Austin TX'}, cookie=self.client)
        sha = self.review(self.client)
        results = parallel(6, lambda i: self.request_code(self.client, 'client', CLIENT_PW, sha).status)
        self.assertEqual(sorted(results), [200] + [400] * 5)  # others told to wait one minute
        self.assertEqual(len(self.codes_sent(CLIENT_EMAIL)), 1)
        with server.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM agreement_codes_v8 WHERE role='client'").fetchone()[0], 1)
        self.assertTrue(self.audit()[0])

    def test_concurrent_wrong_codes_counted_exactly_and_lock_out(self):
        call('POST', '/api/agreement/prepare', {'address': '100 Main St, Austin TX'}, cookie=self.client)
        sha = self.review(self.client)
        self.assertEqual(self.request_code(self.client, 'client', CLIENT_PW, sha).status, 200)
        real = self.codes_sent(CLIENT_EMAIL)[-1]
        wrong = [f'{(int(real) + k) % 1000000:06d}' for k in range(1, 9)]
        results = parallel(8, lambda i: call('POST', '/api/agreement/sign', {'code': wrong[i]}, cookie=self.client))
        self.assertTrue(all(r.status == 400 for r in results))
        with server.db() as c:
            attempts = c.execute("SELECT attempts FROM agreement_codes_v8 WHERE role='client'").fetchone()[0]
        self.assertEqual(attempts, agreement.MAX_ATTEMPTS)  # exactly 5 counted; the rest refused outright
        # Even the correct code is refused once locked out.
        r = call('POST', '/api/agreement/sign', {'code': real}, cookie=self.client)
        self.assertEqual(r.status, 400)
        self.assertIn('Too many', r.json()['error'])
        valid, events = self.audit()
        self.assertTrue(valid)
        self.assertEqual(events.count('incorrect_verification_code'), agreement.MAX_ATTEMPTS)
        self.assertNotIn('signature_recorded', events)

    def test_concurrent_correct_code_signs_once(self):
        call('POST', '/api/agreement/prepare', {'address': '100 Main St, Austin TX'}, cookie=self.client)
        sha = self.review(self.client)
        self.request_code(self.client, 'client', CLIENT_PW, sha)
        code = self.codes_sent(CLIENT_EMAIL)[-1]
        results = parallel(6, lambda i: call('POST', '/api/agreement/sign', {'code': code}, cookie=self.client).status)
        self.assertEqual(sorted(results), [200] + [400] * 5)
        with server.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM agreement_signatures_v8").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM agreement_client_preview_v8").fetchone()[0], 1)
        valid, events = self.audit()
        self.assertTrue(valid)
        self.assertEqual(events.count('signature_recorded'), 1)

    def test_both_parties_sign_at_the_same_moment(self):
        call('POST', '/api/agreement/prepare', {'address': '100 Main St, Austin TX'}, cookie=self.client)
        for who, role, pw in ((self.client, 'client', CLIENT_PW), (self.owner, 'owner', OWNER_PW)):
            self.assertEqual(self.request_code(who, role, pw, self.review(who)).status, 200)
        codes = {'client': self.codes_sent(CLIENT_EMAIL)[-1], 'owner': self.codes_sent(OWNER_EMAIL)[-1]}
        parties = [(self.client, 'client'), (self.owner, 'owner')]
        results = parallel(2, lambda i: call('POST', '/api/agreement/sign', {'code': codes[parties[i][1]]}, cookie=parties[i][0]))
        statuses = sorted(r.status for r in results)
        # Both reviewed the unsigned PDF. The first signature changes the document, so the second
        # signer must review the updated copy: exactly one succeeds now.
        self.assertEqual(statuses, [200, 400])
        loser = next(i for i, r in enumerate(results) if r.status == 400)
        self.assertIn('Review the current agreement', results[loser].json()['error'])
        who, role = parties[loser]
        pw = CLIENT_PW if role == 'client' else OWNER_PW
        self.allow_new_code(role)
        self.assertEqual(self.request_code(who, role, pw, self.review(who)).status, 200)
        email = CLIENT_EMAIL if role == 'client' else OWNER_EMAIL
        final = call('POST', '/api/agreement/sign', {'code': self.codes_sent(email)[-1]}, cookie=who).json()
        self.assertTrue(final['signed'] and final['has_final'] and final['audit_valid'])
        with server.db() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM agreement_final_v8').fetchone()[0], 1)
        valid, events = self.audit()
        self.assertTrue(valid)
        self.assertEqual(events.count('agreement_executed'), 1)
        self.assertEqual(events.count('signature_recorded'), 2)
        # Concurrent downloads of the executed PDF all return identical, verified bytes.
        bodies = parallel(6, lambda i: call('GET', '/documents/signed.pdf', cookie=self.owner if i % 2 else self.client).body)
        self.assertEqual(len(set(bodies)), 1)
        self.assertTrue(bodies[0].startswith(b'%PDF'))

    def test_tampered_final_pdf_is_refused(self):
        self.test_both_parties_sign_at_the_same_moment()
        with server.db() as c:
            c.execute("UPDATE agreement_final_v8 SET pdf=?", (b'%PDF-1.7 tampered',))
        r = call('GET', '/documents/signed.pdf', cookie=self.owner)
        self.assertEqual(r.status, 409)
        self.assertIn('integrity', r.json()['error'])


@unittest.skipUnless(PG, 'set FELTUS_TEST_DATABASE_URL to run PostgreSQL tests')
class PostgresMigration(unittest.TestCase):
    """import-sqlite with a SYNTHETIC SQLite database into a separate throwaway database."""

    def setUp(self):
        self.dbname = 'feltus_import_test'
        base = psycopg.conninfo.conninfo_to_dict(tw.PG_URL)
        with psycopg.connect(tw.PG_URL, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS {self.dbname}')
            conn.execute(f'CREATE DATABASE {self.dbname}')
        base['dbname'] = self.dbname
        self.url = psycopg.conninfo.make_conninfo(**base)

    def tearDown(self):
        with psycopg.connect(tw.PG_URL, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS {self.dbname} WITH (FORCE)')

    def make_sqlite(self):
        self.assertTrue(server.ensure_agreement())  # agreement versions derive from the source PDF
        path = Path(tempfile.mkdtemp(prefix='feltus-sqlite-')) / 'workspace.sqlite3'
        lite = sqlite3.connect(path)
        lite.execute('CREATE TABLE state (id INTEGER PRIMARY KEY, data TEXT)')
        lite.execute('INSERT INTO state VALUES (1, ?)', (json.dumps({'checks': {'0-owner-0': True}, 'notes': {'0': 'n'}, 'start': '2026-11-01', 'blockers': 'b'}),))
        lite.execute('CREATE TABLE messages (id INTEGER PRIMARY KEY, role TEXT, time TEXT, text TEXT)')
        for i in (3, 7, 8):  # non-contiguous ids must be preserved
            lite.execute('INSERT INTO messages VALUES (?,?,?,?)', (i, 'owner' if i % 2 else 'client', f'2026-11-0{i}T10:00:00+00:00', f'synthetic {i}'))
        lite.execute('CREATE TABLE sent (date TEXT, recipient TEXT, PRIMARY KEY(date,recipient))')
        for module in server.AGREEMENT_MODULES:
            module.init(lite)
        lite.execute('INSERT INTO agreement_v8 VALUES (?,?,?,?)', (agreement.VERSION, '1 Test Rd', tw.DOCS['agreement.pdf'], '2026-11-01T00:00:00+00:00'))
        for name in ('agreement_prepared', 'agreement_reviewed'):
            agreement.events(lite, name, 'client', {'synthetic': True})
        lite.commit()
        lite.close()
        return path

    def admin(self, *args):
        env = dict(os.environ, DATABASE_URL=self.url)
        return subprocess.run([sys.executable, str(ROOT / 'scripts' / 'feltus_admin.py'), *args],
                              capture_output=True, text=True, env=env, timeout=120)

    def test_import_preserves_records_ids_and_audit_chain(self):
        path = self.make_sqlite()
        run = self.admin('import-sqlite', str(path))
        self.assertEqual(run.returncode, 0, run.stderr)
        with psycopg.connect(self.url) as conn:
            msgs = conn.execute('SELECT id, role, time, text FROM messages ORDER BY id').fetchall()
            self.assertEqual([m[0] for m in msgs], [3, 7, 8])
            self.assertEqual(msgs[0][3], 'synthetic 3')
            state = json.loads(conn.execute('SELECT data FROM state').fetchone()[0])
            self.assertEqual(state['start'], '2026-11-01')
            pdf = conn.execute('SELECT prepared_pdf FROM agreement_v8').fetchone()[0]
            self.assertEqual(bytes(pdf), tw.DOCS['agreement.pdf'])
            new_id = conn.execute("INSERT INTO messages(role,time,text) VALUES('owner','t','after import') RETURNING id").fetchone()[0]
            self.assertEqual(new_id, 9)  # identity sequence moved past imported ids
        check = self.admin('check')
        self.assertIn('Agreement audit chain valid: True', check.stdout, check.stdout + check.stderr)
        # Refuses to import twice into a non-empty database.
        again = self.admin('import-sqlite', str(path))
        self.assertNotEqual(again.returncode, 0)
        self.assertIn('already has rows', again.stderr + again.stdout)


@unittest.skipUnless(PG, 'set FELTUS_TEST_DATABASE_URL to run PostgreSQL tests')
class PostgresRestarts(unittest.TestCase):
    def test_application_restart_keeps_sessions_and_data(self):
        tw.clear_failures()
        token = login(CLIENT_EMAIL, CLIENT_PW)[1]
        call('POST', '/api/messages', {'text': 'before app restart'}, cookie=token)
        call('POST', '/api/state', {'check': '1-client-1', 'value': True}, cookie=token)
        probe = (
            'import io, json, sys, server\n'
            'def get(path):\n'
            '    out = {}\n'
            "    env = {'REQUEST_METHOD': 'GET', 'PATH_INFO': path, 'wsgi.input': io.BytesIO(), 'HTTP_HOST': 'x',\n"
            "           'HTTP_COOKIE': server.COOKIE + '=' + sys.argv[1]}\n"
            "    body = b''.join(server.app(env, lambda s, h: out.update(s=s)))\n"
            "    return out['s'], json.loads(body)\n"
            "s1, msgs = get('/api/messages')\n"
            "s2, state = get('/api/state')\n"
            "print(json.dumps([s1, msgs['messages'][-1]['text'], s2, state['state']['checks'].get('1-client-1')]))\n"
        )
        run = subprocess.run([sys.executable, '-c', probe, token], capture_output=True, text=True, cwd=str(ROOT),
                             env=dict(os.environ, PYTHONPATH=str(ROOT)), timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout.strip().splitlines()[-1]), ['200 OK', 'before app restart', '200 OK', True])

    @unittest.skipUnless(CONTAINER, 'set FELTUS_TEST_DOCKER_CONTAINER to test database restarts')
    def test_database_outage_fails_closed_then_reconnects(self):
        tw.clear_failures()
        token = login(OWNER_EMAIL, OWNER_PW)[1]
        call('POST', '/api/messages', {'text': 'before database restart'}, cookie=token)
        subprocess.run(['docker', 'stop', CONTAINER], check=True, capture_output=True, timeout=120)
        try:
            r = call('GET', '/api/state', cookie=token)
            self.assertEqual((r.status, r.json()), (500, {'error': 'Server error'}))  # no data, no stack trace
            r = call('POST', '/api/login', {'email': OWNER_EMAIL, 'password': OWNER_PW})
            self.assertEqual(r.status, 500)
            self.assertIsNone(r.header('Set-Cookie'))  # never signs anyone in without the database
        finally:
            subprocess.run(['docker', 'start', CONTAINER], check=True, capture_output=True, timeout=120)
            self.assertTrue(wait_for_db())
        r = call('GET', '/api/messages', cookie=token)  # same session, new connection
        self.assertEqual(r.status, 200)
        self.assertEqual(r.json()['messages'][-1]['text'], 'before database restart')


if __name__ == '__main__':
    unittest.main()
