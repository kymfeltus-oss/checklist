"""Functionality and security tests for the FELTUS workspace WSGI app.

Run (from the repository root):
  py -3.12 -m unittest discover -s tests -v                      # SQLite, development mode
  set FELTUS_TEST_MODE=production  -> production cookie/origin/header rules (still SQLite)
  set FELTUS_TEST_DATABASE_URL=postgresql://...  -> run everything against Postgres
    (use a throwaway database: the suite DROPS and recreates the workspace tables)

All passwords, keys and documents are generated test values. No email is sent:
mail_transport.send_email is replaced by a recorder.
"""
import io
import json
import os
import re
import secrets
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix='feltus-test-'))
MODE = os.getenv('FELTUS_TEST_MODE', 'development')
PG_URL = os.getenv('FELTUS_TEST_DATABASE_URL', '')
if PG_URL and 'sslmode=' not in PG_URL and re.search(r'@(127\.0\.0\.1|localhost)[:/]', PG_URL):
    PG_URL += ('&' if '?' in PG_URL else '?') + 'sslmode=disable'  # local test container has no TLS
OWNER_PW = 'owner-' + secrets.token_urlsafe(12)
CLIENT_PW = 'client-' + secrets.token_urlsafe(12)
CRON = secrets.token_urlsafe(24)

os.environ.update({
    'OWNER_PASSWORD': OWNER_PW, 'CLIENT_PASSWORD': CLIENT_PW,
    'SIGNING_AUDIT_KEY': secrets.token_urlsafe(40), 'CRON_SECRET': CRON,
    'FELTUS_DATA_DIR': str(TMP), 'FELTUS_DOCUMENTS_DIR': str(TMP / 'documents'),
    'RESEND_API_KEY': 'test-not-a-real-key', 'RESEND_FROM': 'FELTUS Test <test@example.invalid>',
    'FELTUS_PRODUCTION': '1' if MODE == 'production' or PG_URL else '0',
})
for key in ('DATABASE_URL', 'POSTGRES_URL', 'VERCEL', 'FELTUS_ALLOWED_HOSTS', 'FELTUS_PUBLIC_ORIGIN', 'SMTP_HOST'):
    os.environ.pop(key, None)
if PG_URL:
    os.environ['DATABASE_URL'] = PG_URL
    os.environ['VERCEL'] = '1'

import fitz  # noqa: E402


def make_agreement_pdf():
    """Six-page stand-in with the same fill-in fields as the private agreement."""
    doc = fitz.open()
    for n in range(6):
        page = doc.new_page(width=612, height=792)
        page.insert_text((40, 60), f'Test agreement page {n + 1}', fontsize=12)
        if n == 0:
            page.insert_text((40, 100), 'Effective date: ____________________ (the "Effective Date")', fontsize=9)
            page.insert_text((40, 130), 'Principal business address: __________________________________________ ("Client")', fontsize=9)
        if n == 5:
            for y in (260, 360):
                page.insert_text((40, y), 'Signature: __________________________________________', fontsize=9)
                page.insert_text((40, y + 30), 'Date: ______________________________________________', fontsize=9)
    data = doc.tobytes()
    doc.close()
    return data


def make_large_pdf(label, size):
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((40, 60), label)
    page.insert_text((40, 90), 'x' * 10)
    doc.set_metadata({'subject': 'padding'})
    data = doc.tobytes()
    doc.close()
    return data + b'\n%' + b'0' * max(0, size - len(data)) + b'\n'


DOCS = {
    'agreement.pdf': make_agreement_pdf(),
    'mockups.pdf': make_large_pdf('OWNER MOCKUPS', 6_000_000),
    'client-mockups.pdf': make_large_pdf('CLIENT MOCKUPS', 5_000_000),
}

import storage  # noqa: E402
if PG_URL:
    import psycopg
    with psycopg.connect(PG_URL) as conn:
        tables = re.findall(r'CREATE TABLE IF NOT EXISTS (\w+)', storage.POSTGRES_SCHEMA)
        conn.execute('DROP TABLE IF EXISTS ' + ', '.join(tables) + ' CASCADE')
    storage.reset_schema_flag()
    storage.ensure_schema()
    with storage.connect() as c:
        import private_documents
        for name, content in DOCS.items():
            private_documents.store(c, name, content)
else:
    (TMP / 'documents').mkdir()
    for name, content in DOCS.items():
        (TMP / 'documents' / name).write_bytes(content)

import mail_transport  # noqa: E402
SENT = []


def fake_send(recipient, subject, text, pdf=None, pdf_filename=None):
    if FAIL_MAIL:
        raise RuntimeError('simulated provider failure')
    SENT.append({'to': recipient, 'subject': subject, 'text': text, 'pdf': pdf})
    return 'test-id'


FAIL_MAIL = False
mail_transport.send_email = fake_send

import agreement  # noqa: E402
import server  # noqa: E402

OWNER_EMAIL = agreement.EMAIL['owner']
CLIENT_EMAIL = agreement.EMAIL['client']
PROD = server.PRODUCTION
HOST = 'workspace.example.test' if PROD else f'127.0.0.1:{server.PORT}'
ORIGIN = ('https://' if PROD else 'http://') + HOST


class Response:
    def __init__(self, status, headers, chunks):
        self.status = int(status.split()[0])
        self.headers = headers
        self.chunks = chunks
        self.body = b''.join(chunks)

    def header(self, name):
        for k, v in self.headers:
            if k.lower() == name.lower():
                return v
        return None

    def all(self, name):
        return [v for k, v in self.headers if k.lower() == name.lower()]

    def json(self):
        return json.loads(self.body)


def call(method, path, body=None, cookie=None, origin='default', headers=None, raw=None):
    data = raw if raw is not None else (b'' if body is None else json.dumps(body).encode())
    environ = {
        'REQUEST_METHOD': method, 'PATH_INFO': path.split('?')[0], 'QUERY_STRING': path.partition('?')[2],
        'wsgi.input': io.BytesIO(data), 'CONTENT_LENGTH': str(len(data)) if data else '',
        'REMOTE_ADDR': '203.0.113.9', 'HTTP_HOST': HOST, 'HTTP_X_REAL_IP': '203.0.113.9',
    }
    if data:
        environ['CONTENT_TYPE'] = 'application/json'
    if method == 'POST' and origin:
        environ['HTTP_ORIGIN'] = ORIGIN if origin == 'default' else origin
    if cookie:
        environ['HTTP_COOKIE'] = f'{server.COOKIE}={cookie}'
    for k, v in (headers or {}).items():
        if k.lower() == 'content-type':
            environ['CONTENT_TYPE'] = v
        else:
            environ['HTTP_' + k.upper().replace('-', '_')] = v
    captured = {}

    def start_response(status, response_headers):
        captured['status'], captured['headers'] = status, response_headers

    chunks = list(server.app(environ, start_response))
    return Response(captured['status'], captured['headers'], chunks)


def login(email, password):
    r = call('POST', '/api/login', {'email': email, 'password': password})
    cookie = None
    for value in r.all('Set-Cookie'):
        m = re.match(re.escape(server.COOKIE) + r'=([^;]*)', value)
        if m:
            cookie = m.group(1)
    return r, cookie


def clear_failures():
    with server.db() as c:
        c.execute('DELETE FROM login_failures')


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        clear_failures()
        cls.owner = login(OWNER_EMAIL, OWNER_PW)[1]
        cls.client = login(CLIENT_EMAIL, CLIENT_PW)[1]
        assert cls.owner and cls.client


class AccessControl(Base):
    PAGES = ('/workspace', '/index.html', '/agreement', '/mockups', '/reporting')
    APIS = ('/api/state', '/api/messages', '/api/reporting', '/api/agreement')
    DOCUMENTS = ('/documents/agreement.pdf', '/documents/agreement-download.pdf', '/documents/signed.pdf',
                 '/documents/prior-v8.pdf', '/documents/prior-v7.pdf', '/documents/legacy-agreement.pdf',
                 '/documents/mockups.pdf', '/documents/mockups-download.pdf', '/documents/owner-mockups.pdf',
                 '/documents/client-mockups.pdf', '/documents/client-mockups-download.pdf',
                 '/documents/owner-mockups-download.pdf', '/previews/client-01.webp', '/previews/owner-01.webp')
    SOURCE_FILES = ('/server.py', '/tasks.json', '/agreement.py', '/storage.py', '/workspace.sqlite3',
                    '/documents/', '/.env', '/vercel.json', '/previews/../server.py', '/index.html.bak')

    def test_pages_redirect_to_sign_in(self):
        for path in self.PAGES:
            r = call('GET', path)
            self.assertEqual((r.status, r.header('Location')), (302, '/'), path)
            self.assertNotIn(b'<html', r.body.lower())

    def test_root_shows_only_sign_in_page(self):
        r = call('GET', '/')
        self.assertEqual(r.status, 200)
        self.assertIn(b'/api/login', r.body)
        self.assertNotIn(b'/api/messages', r.body)
        self.assertIn("frame-ancestors 'self'", r.header('Content-Security-Policy'))

    def test_apis_documents_and_files_require_sign_in(self):
        for path in self.APIS + self.DOCUMENTS + self.SOURCE_FILES:
            r = call('GET', path)
            self.assertEqual(r.status, 401, path)
            self.assertEqual(r.json(), {'error': 'Sign in required'})
        for path in ('/api/state', '/api/messages', '/api/reporting', '/api/agreement/prepare',
                     '/api/agreement/sign', '/api/agreement/resend-signed'):
            self.assertEqual(call('POST', path, {'x': 1}).status, 401, path)

    def test_every_route_in_server_requires_sign_in(self):
        """Discover every path literal in server.py; only the sign-in page and its assets are public."""
        text = (ROOT / 'server.py').read_text(encoding='utf-8')
        routes = sorted(set(re.findall(r"""['"](/[A-Za-z0-9/._-]*)['"]""", text)))
        self.assertGreater(len(routes), 30)
        public_get = {'/': 200, '/robots.txt': 200, '/mobile.css': 200, '/mobile.js': 200,
                      '/login': 302, '/login.html': 302, '/api/cron/daily': 404}
        for path in routes:
            r = call('GET', path)
            if path in public_get:
                self.assertEqual(r.status, public_get[path], path)
            else:
                self.assertIn(r.status, (302, 401), path)
                if r.status == 302:
                    self.assertEqual(r.header('Location'), '/', path)
            self.assertNotIn(b'/api/messages', r.body, path)  # no workspace page leaks
            if path in ('/api/login', '/api/logout'):
                continue
            self.assertEqual(call('POST', path, {'x': 1}).status, 401, path)
        self.assertEqual(call('POST', '/api/login', {}).status, 400)
        self.assertNotIn('Set-Cookie', dict(call('POST', '/api/login', {}).headers))

    def test_forged_and_malformed_cookies_rejected(self):
        for value in ('x', secrets.token_urlsafe(32), self.owner + 'x', '"><script>', ''):
            self.assertEqual(call('GET', '/api/state', cookie=value).status, 401)

    def test_robots_and_no_index(self):
        r = call('GET', '/robots.txt')
        self.assertEqual(r.body, b'User-agent: *\nDisallow: /\n')
        self.assertEqual(r.header('X-Robots-Tag'), 'noindex, nofollow, noarchive')

    def test_security_headers(self):
        r = call('GET', '/api/state', cookie=self.owner)
        self.assertEqual(r.header('X-Content-Type-Options'), 'nosniff')
        self.assertEqual(r.header('X-Frame-Options'), 'SAMEORIGIN')
        self.assertEqual(r.header('Cache-Control'), 'no-store')
        self.assertIsNone(r.header('Server'))
        self.assertEqual(bool(r.header('Strict-Transport-Security')), PROD)

    def test_cross_origin_post_rejected(self):
        for origin in ('https://evil.example', 'https://www.mrgencpsychiatry.com', 'null'):
            r = call('POST', '/api/state', {'blockers': 'x'}, cookie=self.owner, origin=origin)
            self.assertEqual(r.status, 403, origin)
        if PROD:
            self.assertEqual(call('POST', '/api/login', {'email': OWNER_EMAIL, 'password': OWNER_PW}, origin=None).status, 403)

    def test_json_required_and_body_limit(self):
        r = call('POST', '/api/state', raw=b'blockers=x', cookie=self.owner, headers={'Content-Type': 'application/x-www-form-urlencoded'})
        self.assertEqual(r.status, 415)
        r = call('POST', '/api/state', raw=json.dumps({'blockers': 'x' * 30000}).encode(), cookie=self.owner)
        self.assertEqual(r.status, 400)

    def test_other_methods_rejected(self):
        environ = {'REQUEST_METHOD': 'PUT', 'PATH_INFO': '/api/state', 'wsgi.input': io.BytesIO(), 'HTTP_HOST': HOST}
        status = []
        server.app(environ, lambda s, h: status.append(s))
        self.assertTrue(status[0].startswith('405'))


class Sessions(unittest.TestCase):
    def setUp(self):
        clear_failures()

    def test_cookie_flags(self):
        r, token = login(OWNER_EMAIL, OWNER_PW)
        cookie = r.all('Set-Cookie')[0]
        for flag in ('HttpOnly', 'SameSite=Strict', 'Path=/', 'Max-Age=43200'):
            self.assertIn(flag, cookie)
        self.assertNotIn('Domain=', cookie)  # host-only: never shared with the public practice site
        if PROD:
            self.assertTrue(cookie.startswith('__Host-feltus_session='))
            self.assertIn('Secure', cookie)

    def test_session_stored_as_hash_and_survives_new_connections(self):
        _, token = login(CLIENT_EMAIL, CLIENT_PW)
        storage.reset_schema_flag()  # behave like a cold serverless instance
        with server.db() as c:
            self.assertIsNone(c.execute('SELECT 1 FROM sessions WHERE token_hash=?', (token,)).fetchone())
            self.assertIsNotNone(c.execute('SELECT 1 FROM sessions WHERE token_hash=?', (server.hashed(token),)).fetchone())
        r = call('GET', '/api/state', cookie=token)
        self.assertEqual((r.status, r.json()['role']), (200, 'client'))

    def test_logout_revokes_server_side(self):
        _, token = login(OWNER_EMAIL, OWNER_PW)
        self.assertEqual(call('GET', '/api/state', cookie=token).status, 200)
        r = call('POST', '/api/logout', {}, cookie=token)
        self.assertIn('Max-Age=0', r.header('Set-Cookie'))
        self.assertEqual(call('GET', '/api/state', cookie=token).status, 401)

    def test_expired_session_rejected(self):
        _, token = login(OWNER_EMAIL, OWNER_PW)
        with server.db() as c:
            c.execute('UPDATE sessions SET expires_utc=? WHERE token_hash=?', ('2000-01-01T00:00:00.000000+00:00', server.hashed(token)))
        self.assertEqual(call('GET', '/api/state', cookie=token).status, 401)

    def test_wrong_password_and_cross_account_password(self):
        self.assertEqual(login(OWNER_EMAIL, 'wrong-password')[0].status, 401)
        self.assertEqual(login(OWNER_EMAIL, CLIENT_PW)[0].status, 401)
        self.assertEqual(login(CLIENT_EMAIL, OWNER_PW)[0].status, 401)
        self.assertEqual(login('someone@example.com', OWNER_PW)[0].status, 401)
        self.assertEqual(call('POST', '/api/login', {'email': 5, 'password': 'x'}).status, 400)

    def test_login_throttling(self):
        for _ in range(server.MAX_ACCOUNT_FAILURES):
            self.assertEqual(login(CLIENT_EMAIL, 'bad')[0].status, 401)
        r, token = login(CLIENT_EMAIL, CLIENT_PW)  # even the right password is refused while locked
        self.assertEqual((r.status, token), (429, None))
        clear_failures()
        self.assertEqual(login(CLIENT_EMAIL, CLIENT_PW)[0].status, 200)


class Roles(Base):
    def test_client_permissions(self):
        for body in ({'start': '2026-12-01'}, {'blockers': 'x'}, {'note': 0, 'value': 'x'}, {'check': '0-owner-0', 'value': True}):
            self.assertEqual(call('POST', '/api/state', body, cookie=self.client).status, 403, body)
        self.assertEqual(call('POST', '/api/state', {'check': '0-client-0', 'value': True}, cookie=self.client).status, 200)
        self.assertTrue(call('GET', '/api/state', cookie=self.owner).json()['state']['checks']['0-client-0'])

    def test_owner_permissions(self):
        for body in ({'start': '2026-12-01'}, {'blockers': 'Waiting on DNS'}, {'note': 1, 'value': 'Owner note'},
                     {'check': '0-owner-0', 'value': True}, {'check': '0-client-1', 'value': False}):
            self.assertEqual(call('POST', '/api/state', body, cookie=self.owner).status, 200, body)
        state = call('GET', '/api/state', cookie=self.client).json()['state']
        self.assertEqual((state['start'], state['blockers'], state['notes']['1']), ('2026-12-01', 'Waiting on DNS', 'Owner note'))
        self.assertEqual(call('POST', '/api/state', {'start': 'not-a-date'}, cookie=self.owner).status, 400)
        self.assertEqual(call('POST', '/api/state', {'check': '99-owner-0', 'value': True}, cookie=self.owner).status, 400)

    def test_previews_and_mockups_by_role(self):
        self.assertEqual(call('GET', '/previews/owner-01.webp', cookie=self.client).status, 403)
        self.assertEqual(call('GET', '/previews/client-01.webp', cookie=self.client).status, 200)
        self.assertEqual(call('GET', '/previews/owner-01.webp', cookie=self.owner).status, 200)
        self.assertEqual(call('GET', '/previews/..%2Fserver.py', cookie=self.owner).status, 404)
        for path in ('/documents/owner-mockups.pdf', '/documents/owner-mockups-download.pdf'):
            self.assertEqual(call('GET', path, cookie=self.client).status, 403)
        r = call('GET', '/documents/mockups.pdf', cookie=self.client)  # client is given the client edition
        self.assertEqual(r.body, DOCS['client-mockups.pdf'])
        r = call('GET', '/documents/mockups-download.pdf', cookie=self.owner)
        self.assertEqual(r.body, DOCS['mockups.pdf'])
        self.assertIn('attachment', r.header('Content-Disposition'))

    def test_large_documents_are_streamed_in_chunks(self):
        r = call('GET', '/documents/owner-mockups.pdf', cookie=self.owner)
        self.assertEqual((r.status, r.header('Content-Type')), (200, 'application/pdf'))
        self.assertEqual(int(r.header('Content-Length')), len(DOCS['mockups.pdf']))
        self.assertGreater(len(r.chunks), 4)
        self.assertTrue(all(len(c) <= server.STREAM_CHUNK for c in r.chunks))
        self.assertEqual(r.header('Cache-Control'), 'private, no-store')


class Chat(Base):
    def test_history_timestamps_order_and_alerts(self):
        global FAIL_MAIL
        SENT.clear()
        for who, text in ((self.owner, 'Hello from owner'), (self.client, 'Reply from client')):
            r = call('POST', '/api/messages', {'text': '  ' + text + '  '}, cookie=who)
            self.assertEqual(r.json(), {'ok': True, 'email_alert_queued': True})
        msgs = call('GET', '/api/messages', cookie=self.client).json()
        self.assertTrue(msgs['email_notifications_available'])
        tail = msgs['messages'][-2:]
        self.assertEqual([(m['role'], m['text']) for m in tail], [('owner', 'Hello from owner'), ('client', 'Reply from client')])
        for m in tail:
            self.assertRegex(m['time'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d.*\+00:00$')
        # Alerts go to the opposite party only and never include message text.
        self.assertEqual([s['to'] for s in SENT], [CLIENT_EMAIL, OWNER_EMAIL])
        self.assertTrue(all('Hello' not in s['text'] and 'Reply' not in s['text'] for s in SENT))
        # A failed alert stays queued and is retried by the cron job.
        FAIL_MAIL = True
        try:
            call('POST', '/api/messages', {'text': 'Retry me'}, cookie=self.owner)
        finally:
            FAIL_MAIL = False
        with server.db() as c:
            self.assertEqual(c.execute("SELECT status FROM message_alerts ORDER BY message_id DESC LIMIT 1").fetchone()[0], 'pending')
        r = call('GET', '/api/cron/daily', headers={'Authorization': 'Bearer ' + CRON})
        self.assertEqual(r.status, 200)
        self.assertGreaterEqual(r.json()['alerts'], 1)
        with server.db() as c:
            self.assertEqual(c.execute("SELECT status FROM message_alerts ORDER BY message_id DESC LIMIT 1").fetchone()[0], 'sent')

    def test_message_validation(self):
        for text in ('', '   ', 'x' * 2001, 5, None):
            self.assertEqual(call('POST', '/api/messages', {'text': text}, cookie=self.client).status, 400)

    def test_paginated_history_and_search_cover_older_records(self):
        prefix = 'chat-pagination-' + secrets.token_hex(8)
        with server.db() as c:
            c.execute("""
                WITH RECURSIVE fixture(n) AS (
                    SELECT 0 UNION ALL SELECT n+1 FROM fixture WHERE n<1040
                )
                INSERT INTO messages(role,time,text)
                SELECT 'owner', '2026-01-01T00:00:00+00:00',
                       ? || CASE WHEN n=0 THEN ' target %_!' ELSE ' other ' END || CAST(n AS TEXT)
                FROM fixture
            """, (prefix,))
            first = c.execute('SELECT MIN(id) FROM messages WHERE text LIKE ?', (prefix+'%',)).fetchone()[0]
        try:
            legacy = call('GET', '/api/messages', cookie=self.client).json()
            self.assertEqual(len(legacy['messages']), 500)
            latest = call('GET', f'/api/messages?limit=40&read_after={first-1}', cookie=self.client).json()
            self.assertEqual(latest['unread_count'], 100)
            self.assertEqual(len(latest['messages']), 40)
            self.assertEqual(latest['next_before'], latest['messages'][0]['id'])
            older = call('GET', '/api/messages?limit=40&before='+latest['next_before'], cookie=self.owner).json()
            self.assertEqual(len(older['messages']), 40)
            self.assertEqual(int(older['messages'][-1]['id'])+1, int(latest['messages'][0]['id']))
            delta = call('GET', f'/api/messages?limit=2&after={first-1}&read_after={first-1}', cookie=self.owner).json()
            self.assertEqual([int(m['id']) for m in delta['messages']], [first, first+1])
            self.assertEqual(delta['next_after'], str(first+1))
            self.assertEqual(delta['unread_count'], 0)
            needle = prefix.upper()+' TARGET %_!'
            recent_search = call('POST', '/api/messages/search', {'query': needle}, cookie=self.client).json()
            self.assertEqual(recent_search['messages'], [])
            self.assertIsNotNone(recent_search['next_before'])
            older_search = call('POST', '/api/messages/search',
                                {'query': needle, 'before': recent_search['next_before']}, cookie=self.owner).json()
            self.assertEqual([m['id'] for m in older_search['messages']], [str(first)])
            self.assertEqual(older_search['messages'][0]['time'], '2026-01-01T00:00:00+00:00')
            self.assertEqual(older_search['messages'][0]['role'], 'owner')
            self.assertEqual(older_search['messages'][0]['text'], prefix+' target %_!0')
        finally:
            with server.db() as c:
                c.execute('DELETE FROM messages WHERE text LIKE ?', (prefix+'%',))

    def test_chat_filters_require_authentication_and_valid_cursors(self):
        self.assertEqual(call('GET', '/api/messages?limit=1&read_after=0').status, 401)
        self.assertEqual(call('POST', '/api/messages/search', {'query': 'fixture'}).status, 401)
        for query in ('limit=101', 'limit=2&limit=3', 'before=1&after=2', 'after=-1',
                      'before=9223372036854775808', 'read_after=NaN', 'role=owner'):
            self.assertEqual(call('GET', '/api/messages?'+query, cookie=self.client).status, 400)
        for body in ({'query': ''}, {'query': 42}, {'query': 'x'*121}, {'query': 'x\0'},
                     {'query': 'fixture', 'before': '0'}, {'query': 'fixture', 'before': 5}):
            self.assertEqual(call('POST', '/api/messages/search', body, cookie=self.owner).status, 400)

    def test_cron_requires_secret(self):
        self.assertEqual(call('GET', '/api/cron/daily').status, 404)
        self.assertEqual(call('GET', '/api/cron/daily', headers={'Authorization': 'Bearer wrong'}).status, 404)
        self.assertEqual(call('GET', '/api/cron/daily', cookie=self.owner).status, 404)

    def test_due_reminders_sent_once_per_day(self):
        import datetime as dt
        SENT.clear()
        today = dt.datetime.now(server.TZ).replace(hour=10)
        start = today.date() - dt.timedelta(days=server.W[0][2] - 1)  # week 1 tasks fall due today
        call('POST', '/api/state', {'start': start.isoformat()}, cookie=self.owner)
        with server.db() as c:
            c.execute('DELETE FROM sent')
        self.assertEqual(server.send_due_reminders(today), 2)
        self.assertEqual(server.send_due_reminders(today), 0)
        self.assertEqual(sorted(s['to'] for s in SENT), sorted([OWNER_EMAIL, CLIENT_EMAIL]))
        self.assertEqual(server.send_due_reminders(today.replace(hour=8)), 0)


class Reporting(Base):
    def test_submit_and_list(self):
        good = {'acknowledge': True, 'period_days': 30, 'period_end': '2026-11-30', 'headway_url': 'https://headway.co/providers/test',
                'states': 'TX', 'services': 'Psychiatry', 'booked': 12, 'completed': 9, 'zocdoc_spend': '125.50', 'notes': 'Aggregate only'}
        r = call('POST', '/api/reporting', good, cookie=self.client)
        self.assertEqual(r.json(), {'ok': True, 'source': 'manual aggregate entry', 'submitted_by': 'client'})
        report = call('GET', '/api/reporting', cookie=self.owner).json()['reports'][0]
        self.assertEqual((report['zocdoc_spend_cents'], report['booked'], report['submitted_role']), (12550, 12, 'client'))
        for bad in ({**good, 'acknowledge': False}, {**good, 'period_days': 7}, {**good, 'headway_url': 'https://evil.example/providers/x'},
                    {**good, 'booked': -1}, {**good, 'zocdoc_spend': '1.005'}, {**good, 'period_end': '2999-01-01'}):
            self.assertEqual(call('POST', '/api/reporting', bad, cookie=self.owner).status, 400)


class Agreement(Base):
    def otp_code(self, email):
        message = [s for s in SENT if s['to'] == email and 'verification code' in s['subject']][-1]
        return re.search(r'code is (\d{6})', message['text']).group(1)

    def review(self, who):
        status = call('GET', '/api/agreement', cookie=who).json()
        r = call('POST', '/api/agreement/reviewed', {'doc_sha': status['doc_sha'], 'confirmed': True}, cookie=who)
        self.assertEqual(r.status, 200, r.body)
        return r.json()['doc_sha']

    def sign(self, who, role, email, password):
        sha = self.review(who)
        name = agreement.NAMES[role]
        r = call('POST', '/api/agreement/request-code', {'doc_sha': sha, 'name': name, 'consent': True, 'password': 'wrong'}, cookie=who)
        self.assertEqual(r.status, 403)
        r = call('POST', '/api/agreement/request-code', {'doc_sha': sha, 'name': name, 'consent': True, 'password': password}, cookie=who)
        self.assertEqual(r.status, 200, r.body)
        bad = call('POST', '/api/agreement/sign', {'code': '000000' if self.otp_code(email) != '000000' else '111111'}, cookie=who)
        self.assertEqual(bad.status, 400)
        r = call('POST', '/api/agreement/sign', {'code': self.otp_code(email)}, cookie=who)
        self.assertEqual(r.status, 200, r.body)
        return r.json()

    def test_full_two_party_signing(self):
        SENT.clear()
        self.assertEqual(call('POST', '/api/agreement/prepare', {'address': '100 Main St, Austin TX'}, cookie=self.owner).status, 403)
        r = call('POST', '/api/agreement/prepare', {'address': '100 Main St, Austin TX'}, cookie=self.client)
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual(call('POST', '/api/agreement/prepare', {'address': 'Other'}, cookie=self.client).status, 400)
        self.assertEqual(call('GET', '/documents/signed.pdf', cookie=self.client).status, 409)
        self.sign(self.client, 'client', CLIENT_EMAIL, CLIENT_PW)
        final = self.sign(self.owner, 'owner', OWNER_EMAIL, OWNER_PW)
        self.assertTrue(final['signed'] and final['has_final'] and final['audit_valid'])
        self.assertEqual(call('POST', '/api/agreement/resend-signed', {'x': 1}, cookie=self.client).status, 403)
        for who in (self.owner, self.client):
            r = call('GET', '/documents/signed.pdf', cookie=who)
            self.assertEqual((r.status, r.header('Content-Type')), (200, 'application/pdf'))
            self.assertIn('attachment', r.header('Content-Disposition'))
            doc = fitz.open(stream=r.body, filetype='pdf')
            self.assertEqual(doc.page_count, 7)
            self.assertIn('Electronic Signature & Verification Record', doc[6].get_text())
            self.assertIn('100 Main St, Austin TX', doc[0].get_text())
        executed = [s for s in SENT if 'fully executed' in s['subject']]
        self.assertEqual(sorted(s['to'] for s in executed), sorted([OWNER_EMAIL, CLIENT_EMAIL]))
        self.assertTrue(all(s['pdf'].startswith(b'%PDF') for s in executed))
        with server.db() as c:
            self.assertTrue(agreement.audit_valid(c))
            c.execute("UPDATE agreement_events_v8 SET detail='{}' WHERE id=(SELECT MIN(id) FROM agreement_events_v8)")
            self.assertFalse(agreement.audit_valid(c))  # tampering is detected
            c.rollback()


class PostgresTranslation(unittest.TestCase):
    """Every SQL statement in the app must translate to valid-looking Postgres."""

    def statements(self):
        found = []
        for name in ('server.py', 'agreement.py', 'agreement_archive_v8.py', 'agreement_v7.py', 'agreement_legacy.py', 'private_documents.py'):
            text = (ROOT / name).read_text(encoding='utf-8')
            found += re.findall(r"execute\(\s*(?:'''|\"|')((?:SELECT|INSERT|UPDATE|DELETE|CREATE)[^\"']*?)(?:'''|\"|')", text, re.S)
        return found

    def test_all_statements_translate(self):
        stmts = self.statements()
        self.assertGreater(len(stmts), 60)
        for sql in stmts:
            out = storage.translate(sql)
            if sql.lstrip().upper().startswith('CREATE'):
                self.assertIsNone(out)
                continue
            self.assertNotIn('?', out, sql)
            self.assertNotRegex(out, r'(?i)INSERT\s+OR', sql)
            self.assertEqual(out.count('%s'), sql.count('?'), sql)

    def test_upserts(self):
        out = storage.translate('INSERT OR REPLACE INTO agreement_codes_v8 VALUES(?,?,?,?,?,?,?)')
        self.assertEqual(out, 'INSERT INTO agreement_codes_v8 (version, role, doc_sha, code_hash, created_utc, expires_utc, attempts) '
                              'VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (version, role) DO UPDATE SET doc_sha=EXCLUDED.doc_sha, '
                              'code_hash=EXCLUDED.code_hash, created_utc=EXCLUDED.created_utc, expires_utc=EXCLUDED.expires_utc, attempts=EXCLUDED.attempts')
        self.assertEqual(storage.translate("INSERT OR IGNORE INTO state VALUES(1,?)"), 'INSERT INTO state VALUES(1,%s) ON CONFLICT DO NOTHING')
        self.assertEqual(storage.translate("SELECT 1 WHERE x='a?%' AND y=?"), "SELECT 1 WHERE x='a?%%' AND y=%s")

    def test_schema_matches_sqlite_column_order(self):
        """Positional INSERT ... VALUES(...) statements need identical column order in both databases."""
        import sqlite3
        lite = sqlite3.connect(':memory:')
        for module in server.AGREEMENT_MODULES:
            module.init(lite)
        for name in ('agreement_v8', 'agreement_signatures_v8', 'agreement_client_preview_v8', 'agreement_final_v8',
                     'agreement_reviews_v8', 'agreement_codes_v8', 'agreement_delivery_v8', 'agreement_v6', 'executed_v6',
                     'signatures_v6', 'agreement_v7', 'signatures_v7', 'executed_v7'):
            sqlite_cols = [r[1] for r in lite.execute(f'PRAGMA table_info({name})')]
            pg_def = re.search(r'CREATE TABLE IF NOT EXISTS ' + name + r' \((.*?)\);', storage.POSTGRES_SCHEMA, re.S).group(1)
            pg_cols = [part.split()[0] for part in re.split(r',\s*(?![^()]*\))', pg_def) if not part.strip().upper().startswith('PRIMARY KEY')]
            self.assertEqual(pg_cols, sqlite_cols, name)


class Configuration(unittest.TestCase):
    def test_fails_closed_without_secrets(self):
        saved = os.environ.pop('CLIENT_PASSWORD')
        try:
            self.assertEqual(call('GET', '/').status, 503)
            self.assertEqual(call('POST', '/api/login', {'email': OWNER_EMAIL, 'password': OWNER_PW}).status, 503)
        finally:
            os.environ['CLIENT_PASSWORD'] = saved
        if PROD:
            saved = os.environ.pop('SIGNING_AUDIT_KEY')
            try:
                self.assertEqual(call('GET', '/').status, 503)
            finally:
                os.environ['SIGNING_AUDIT_KEY'] = saved

    def test_host_allowlist(self):
        os.environ['FELTUS_ALLOWED_HOSTS'] = 'workspace.mrgencpsychiatry.com'
        try:
            self.assertEqual(call('GET', '/').status, 404)
            self.assertEqual(call('GET', '/', headers={'Host': 'workspace.mrgencpsychiatry.com'}).status, 200)
            self.assertEqual(call('GET', '/api/state', cookie='x' * 40).status, 404)
            # Cron keeps working on the deployment host; it is protected by its secret instead.
            self.assertEqual(call('GET', '/api/cron/daily').status, 404)
            self.assertEqual(call('GET', '/api/cron/daily', headers={'Authorization': 'Bearer ' + CRON}).status, 200)
        finally:
            del os.environ['FELTUS_ALLOWED_HOSTS']


if __name__ == '__main__':
    unittest.main()
