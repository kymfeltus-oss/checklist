"""Private document storage for the source agreement and mockup PDFs.

Production (Postgres): documents live in the ``private_documents`` table and are
only ever returned through authenticated workspace routes. They are uploaded
by the owner with ``scripts/feltus_admin.py upload-docs`` from a local copy and
are never committed to GitHub.

Local development: documents are read from FELTUS_DOCUMENTS_DIR (default
``./documents``), which .gitignore excludes.
"""
import datetime as dt
import hashlib
import os
from pathlib import Path

import storage

ROOT = Path(__file__).resolve().parent
NAMES = ('agreement.pdf', 'mockups.pdf', 'client-mockups.pdf')
_cache = {}


def documents_dir():
    return Path(os.getenv('FELTUS_DOCUMENTS_DIR', str(ROOT / 'documents')))


def load(name):
    """Return the document bytes, or b'' when it is not installed or unreachable."""
    if name not in NAMES:
        raise ValueError('Unknown private document')
    if name in _cache:
        return _cache[name]
    data = b''
    try:
        if storage.is_postgres():
            with storage.connect() as c:
                row = c.execute('SELECT content, sha256 FROM private_documents WHERE name=?', (name,)).fetchone()
            if row:
                if hashlib.sha256(row[0]).hexdigest() != row[1]:
                    print('Private document integrity check failed:', name, flush=True)
                else:
                    data = row[0]
        else:
            path = documents_dir() / name
            if path.is_file():
                data = path.read_bytes()
    except Exception as exc:  # never crash an import on a storage outage
        print('Private document load failed:', name, type(exc).__name__, flush=True)
        return b''
    if data:
        _cache[name] = data
    return data


def initial(name):
    """Document bytes for module import time. On Postgres this is deferred (b'') so a cold
    start never waits on the database; server.ensure_agreement() loads it on first use."""
    return b'' if storage.is_postgres() else load(name)


def store(c, name, content):
    """Insert or replace one document (owner-run admin script only)."""
    if name not in NAMES:
        raise ValueError('Unknown private document')
    if not content.startswith(b'%PDF'):
        raise ValueError(name + ' is not a PDF file')
    digest = hashlib.sha256(content).hexdigest()
    c.execute('DELETE FROM private_documents WHERE name=?', (name,))
    c.execute('INSERT INTO private_documents (name, content, sha256, size, uploaded_utc) VALUES (?,?,?,?,?)',
              (name, content, digest, len(content), dt.datetime.now(dt.timezone.utc).isoformat()))
    _cache.pop(name, None)
    return digest


def clear_cache():
    _cache.clear()
