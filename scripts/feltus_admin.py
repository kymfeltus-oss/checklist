"""Owner-run administration for the FELTUS workspace database.

Run from the repository root on the owner's computer, with DATABASE_URL (and,
for import/check, SIGNING_AUDIT_KEY) set in the shell environment. Nothing here
prints passwords, keys, message text or document contents.

  py scripts/feltus_admin.py check
  py scripts/feltus_admin.py schema
  py scripts/feltus_admin.py upload-docs  "C:\\path\\to\\documents"
  py scripts/feltus_admin.py import-sqlite "C:\\path\\to\\workspace.sqlite3"
  py scripts/feltus_admin.py revoke-sessions
"""
import argparse
import hashlib
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import storage  # noqa: E402
import private_documents  # noqa: E402

# Vercel returns at most 4.5 MB per non-streamed response; larger files rely on streaming.
STREAM_WARNING = 4_400_000
IMPORT_TABLES = (
    'state', 'messages', 'sent', 'message_alerts', 'performance_snapshots',
    'agreement_v6', 'executed_v6', 'signatures_v6',
    'agreement_v7', 'signatures_v7', 'executed_v7',
    'agreement_v8', 'agreement_reviews_v8', 'agreement_codes_v8', 'agreement_signatures_v8',
    'agreement_client_preview_v8', 'agreement_final_v8', 'agreement_events_v8', 'agreement_delivery_v8',
)
IDENTITY_TABLES = ('messages', 'performance_snapshots', 'agreement_events_v8')


def require_postgres():
    if not storage.is_postgres():
        raise SystemExit('Set DATABASE_URL to the Neon (Postgres) connection string first.')
    storage.ensure_schema()


def pg_columns(c, table):
    rows = c.execute("SELECT column_name FROM information_schema.columns WHERE table_name=? ORDER BY ordinal_position", (table,)).fetchall()
    return [r[0] for r in rows]


def cmd_schema(_):
    require_postgres()
    print('Schema is in place.')


def cmd_check(_):
    import server
    problems = server.config_problems()
    print('Configuration problems:', ', '.join(problems) if problems else 'none')
    require_postgres()
    with storage.connect() as c:
        for name in private_documents.NAMES:
            row = c.execute('SELECT size, sha256 FROM private_documents WHERE name=?', (name,)).fetchone()
            print(f'  {name}:', f'{row[0]:,} bytes, sha256 {row[1][:16]}...' if row else 'NOT INSTALLED')
        for table in ('messages', 'performance_snapshots', 'agreement_signatures_v8', 'agreement_events_v8', 'sessions'):
            print(f'  {table}: {c.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]} rows')
    import agreement
    if not server.ensure_agreement():
        print('  agreement.pdf is not installed yet: signing pages will show "not installed".')
    with storage.connect() as c:  # the audit chain verifies with SIGNING_AUDIT_KEY alone
        print('Agreement audit chain valid:', agreement.audit_valid(c))


def cmd_upload_docs(args):
    require_postgres()
    folder = Path(args.folder)
    with storage.connect() as c:
        c.lock()
        for name in private_documents.NAMES:
            path = folder / name
            if not path.is_file():
                print(f'  {name}: not found in {folder}, skipped')
                continue
            content = path.read_bytes()
            digest = hashlib.sha256(content).hexdigest()
            existing = c.execute('SELECT sha256 FROM private_documents WHERE name=?', (name,)).fetchone()
            if existing and existing[0] == digest:
                print(f'  {name}: already installed (unchanged)')
                continue
            if name == 'agreement.pdf' and existing and not args.force:
                # Every agreement version id is derived from these exact bytes.
                raise SystemExit('agreement.pdf already installed with different bytes. Replacing it would detach '
                                 'existing signature records. Re-run with --force only if that is intended.')
            private_documents.store(c, name, content)
            note = ' (served by streaming; verify on a protected preview)' if len(content) > STREAM_WARNING else ''
            print(f'  {name}: stored {len(content):,} bytes, sha256 {digest[:16]}...{note}')
    print('Done. Redeploy (or wait for new instances) so running instances reload documents.')


def cmd_import_sqlite(args):
    require_postgres()
    source = Path(args.sqlite)
    if not source.is_file():
        raise SystemExit('SQLite file not found.')
    src = sqlite3.connect(f'file:{source}?mode=ro', uri=True)
    existing = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    with storage.connect() as c:
        c.lock()
        for table in IMPORT_TABLES:
            if table == 'state':
                continue
            if c.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]:
                raise SystemExit(f'Target table {table} already has rows; import only into an empty database.')
        for table in IMPORT_TABLES:
            if table not in existing:
                continue
            src_cols = [r[1] for r in src.execute(f'PRAGMA table_info({table})')]
            cols = [col for col in pg_columns(c, table) if col in src_cols]
            rows = src.execute(f'SELECT {", ".join(cols)} FROM {table}').fetchall()
            if table == 'state':
                c.execute('DELETE FROM state')
            marks = ','.join('?' * len(cols))
            for row in rows:
                c.raw.execute(storage._placeholders(f'INSERT INTO {table} ({", ".join(cols)}) VALUES ({marks})'), row)
            print(f'  {table}: {len(rows)} rows')
        for table in IDENTITY_TABLES:
            c.raw.execute(f"SELECT setval(pg_get_serial_sequence('{table}','id'), COALESCE((SELECT MAX(id) FROM {table}),0)+1, false)")
    src.close()
    print('Import committed. Run "check" with the ORIGINAL SIGNING_AUDIT_KEY to confirm the audit chain is valid.')


def cmd_revoke_sessions(_):
    require_postgres()
    with storage.connect() as c:
        c.execute('DELETE FROM sessions')
    print('All sessions revoked; both users must sign in again.')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('check').set_defaults(func=cmd_check)
    sub.add_parser('schema').set_defaults(func=cmd_schema)
    up = sub.add_parser('upload-docs')
    up.add_argument('folder')
    up.add_argument('--force', action='store_true')
    up.set_defaults(func=cmd_upload_docs)
    imp = sub.add_parser('import-sqlite')
    imp.add_argument('sqlite')
    imp.set_defaults(func=cmd_import_sqlite)
    sub.add_parser('revoke-sessions').set_defaults(func=cmd_revoke_sessions)
    args = parser.parse_args()
    args.func(args)


if __name__ == '__main__':
    main()
