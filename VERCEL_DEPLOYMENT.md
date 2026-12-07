# FELTUS Implementation Workspace on Vercel

Status: **prepared, not deployed.** Nothing in this repository provisions a service, creates a
database, or publishes the site. Every step below is for the owner to run after approving it.

- Vercel project: `feltus-private-workspace` (a separate project; no link to the public practice website)
- Target domain: `workspace.mrgencpsychiatry.com`
- Repository: `kymfeltus-oss/checklist`

## What changed for Vercel

| Before (local / Render) | On Vercel |
| --- | --- |
| `ThreadingHTTPServer` | Same request handler, exposed as the WSGI `app` in `server.py` (`[tool.vercel] entrypoint = "server:app"`). `python server.py` still runs locally. |
| SQLite file on a disk | Postgres (`DATABASE_URL`, Neon Free plan via the Vercel Marketplace). SQLite is still used locally when `DATABASE_URL` is unset. Schema is created automatically (`storage.py`). |
| In-memory sessions (lost on restart) | Sessions in Postgres: random 256-bit token in a `__Host-` cookie (HttpOnly, Secure, SameSite=Strict, host-only); only its SHA-256 hash is stored; logout deletes it; 12-hour expiry. |
| `time.sleep` login delay only | Database-backed throttling: 10 failures per account or 30 per IP in 15 minutes → HTTP 429. |
| Private PDFs in `/var/data/documents` | `private_documents` table in Postgres (owner-uploaded, never in Git), served only through signed-in routes; large PDFs are streamed in 1 MiB chunks. |
| Background threads for alerts/reminders | Message alerts are sent right after a message is saved; Vercel Cron (`/api/cron/daily`, protected by `CRON_SECRET`) sends due-task reminders, retries failed alerts and purges expired sessions. |
| Single-process lock | Postgres advisory lock serialises writes across instances (checklist state, signing audit chain). |

Unchanged: every HTML/CSS/JS file (approved desktop and mobile designs), routes, the owner/client
permission rules, chat (history, timestamps, auto-scroll, 5-second refresh, email alerts), reporting
validation, and the agreement signing logic (`agreement*.py` only load the source PDF differently).

Security additions: `Content-Security-Policy` on pages, `X-Robots-Tag: noindex`, `robots.txt`
disallow-all, optional host allowlist (`FELTUS_ALLOWED_HOSTS`), and the app refuses to serve
(HTTP 503) while passwords, `SIGNING_AUDIT_KEY` or `DATABASE_URL` are missing.
`X-Frame-Options` is now `SAMEORIGIN` (was `DENY`): `DENY` blocked the agreement PDF that the
agreement page embeds in an iframe. Framing by other sites is still blocked.

## Blockers and decisions for the owner

1. **Vercel plan.** Vercel's terms limit the free Hobby plan to non-commercial personal use, and
   Hobby cron jobs run once a day with up to an hour's delay. A client workspace is commercial use,
   so plan on **Vercel Pro (paid)**. Not provisioned; needs your approval.
2. **Database (free).** Add Neon from the Vercel Marketplace on the **Free** plan, region
   `us-east-1` (Washington, D.C., to match Vercel's default `iad1`). It sets `DATABASE_URL`.
3. **20 MB mockup PDFs.** Vercel limits buffered responses to 4.5 MB. `mockups.pdf` (≈20.6 MB) and
   `client-mockups.pdf` (≈20.2 MB) are streamed; the docs say Python can stream, but this must be
   confirmed on a protected preview (check 4 below). If it fails, the fallback is compressed copies
   under 4.4 MB, which changes image quality and needs your approval.
4. **The GitHub repository is public.** The mockup preview images (`previews/*.webp`), the source
   code and both account email addresses are visible to anyone on GitHub, regardless of the site's
   login. Making the repository private is recommended (Vercel can deploy private repositories).
5. **DNS for `workspace.mrgencpsychiatry.com`** is controlled by whoever manages the practice's
   domain. Add only a `CNAME workspace → cname.vercel-dns.com` record (or the value Vercel shows);
   do not change the apex or `www` records that serve the public practice website.
6. **Postgres is tested locally, not on Neon.** See Test results below. Neon-specific behaviour
   (pooled connections, TLS, scale-to-zero resume time) is covered only by the preview checks.
7. **Email** (verification codes, alerts, signed copies) needs a Resend sender on a verified domain.
   Without it, signing cannot proceed (by design).
8. **No PHI.** Neither Vercel nor Neon free plans come with a BAA. The workspace must keep holding
   aggregate, non-clinical information only.

## Vercel entry point

- `pyproject.toml` → `[tool.vercel] entrypoint = "server:app"`; `server.py` (repository root, which
  Vercel also auto-detects) defines the WSGI callable `app`. Every request goes to this one function,
  so authentication is enforced in one place.
- Python 3.12 (`requires-python = ">=3.12,<3.13"`); dependencies in `pyproject.toml` and
  `requirements.txt` (identical): `pymupdf`, `tzdata`, `psycopg[binary]`.
- `vercel.json` intentionally has no `functions` block: Vercel's docs don't say how to name a
  `pyproject` entrypoint there, and a mismatched name fails the build. Default max duration applies.
- Importing the app never contacts the database, so a cold start does not wait on Neon.
- `.vercelignore` keeps tests, scripts, local data, PDFs and keys out of the upload.

## Environment variables (exact names)

Set in Vercel → Project → Settings → Environment Variables. Mark secrets **Sensitive**. For the first
preview, scope them to **Preview** only (optionally only the `vercel-staging` branch).

| Name | Required | Value |
| --- | --- | --- |
| `DATABASE_URL` | Yes | Set automatically when the Neon integration is connected (pooled URL with `sslmode=require`). `POSTGRES_URL` is accepted as a fallback. The app refuses `sslmode=disable/allow/prefer` for remote hosts on Vercel. |
| `OWNER_PASSWORD` | Yes | Owner sign-in password, 12+ characters, different from the client's. |
| `CLIENT_PASSWORD` | Yes | Client sign-in password, 12+ characters. |
| `SIGNING_AUDIT_KEY` | Yes | 32+ characters. For a preview with test data, use a **separate preview-only key**. Production must use the original key that signed the existing records. |
| `CRON_SECRET` | Production | 16+ random characters. Vercel Cron runs only on production deployments, so it is unused on previews. |
| `RESEND_API_KEY` | For email | Resend API key (verification codes, message alerts, signed copies). Without it, signing is unavailable and alerts are inactive. |
| `RESEND_FROM` | For email | Verified sender, for example `FELTUS LABS <notifications@your-verified-domain>`. |
| `FELTUS_ALLOWED_HOSTS` | Production | `workspace.mrgencpsychiatry.com`. Leave **unset on previews**: it rejects every other host name. |
| `FELTUS_PUBLIC_ORIGIN` | Production | `https://workspace.mrgencpsychiatry.com`. Leave unset on previews (same-host POSTs are already allowed). |

Set by Vercel itself, do not add: `VERCEL` (turns on production mode: `__Host-` secure cookie,
HSTS, HTTPS origin checks). `FELTUS_PRODUCTION`, `FELTUS_DATA_DIR`, `FELTUS_DOCUMENTS_DIR` and the
`SMTP_*` names are for local or legacy use only.

## Staging branch workflow

- Preview deployments come from the `vercel-staging` branch, never from `main`.
- `vercel.json` sets `git.deploymentEnabled.main = false`, which stops pushes to `main` from
  deploying once this configuration is merged there. Until then, also check the project's
  Git settings before connecting the repository.
- Pushing `vercel-staging` to a Vercel-connected repository starts a preview build. Push only after
  the Neon database and the Preview variables above are configured (without them the preview
  answers 503 "Workspace is not configured", which is safe but not useful).
- Keep **Deployment Protection → Vercel Authentication** on. Do not add the production domain yet.
- Use test data only on the preview: no `import-sqlite` of production records. Upload the
  documents with `upload-docs` only to the preview's own Neon database or branch.

## Owner setup (after approval)

1. In Vercel, import `kymfeltus-oss/checklist` as project `feltus-private-workspace`
   (Framework preset: Other). Keep **Deployment Protection → Vercel Authentication** on.
2. Add Neon (Free) from Storage → Marketplace and connect it to this project.
3. Environment variables: see the table above (names also in `.env.example`).
   - Production `SIGNING_AUDIT_KEY` **must be the key that signed the existing records**: the value of the
     existing `SIGNING_AUDIT_KEY`, or the contents of `.feltus-signing-audit-key` in the old data
     folder. A new key makes every existing audit chain report invalid.
4. On your own computer, with the Neon connection string in the shell (never in a file in Git):

   ```powershell
   $env:DATABASE_URL = Read-Host "Neon connection string"
   $env:SIGNING_AUDIT_KEY = Read-Host "Original signing audit key"
   py -3.12 scripts/feltus_admin.py schema
   py -3.12 scripts/feltus_admin.py import-sqlite "<old data folder>\workspace.sqlite3"
   py -3.12 scripts/feltus_admin.py upload-docs "<private documents folder>"
   py -3.12 scripts/feltus_admin.py check
   ```

   `import-sqlite` opens the SQLite file read-only, refuses to run into a non-empty database, keeps
   message ids and timestamps, and `check` must report `Agreement audit chain valid: True`.
   Upload the original `agreement.pdf` byte-for-byte: agreement version ids derive from its bytes.
5. Deploy a **preview** (protected by Vercel Authentication) and run the checks below.
6. Only then add the domain `workspace.mrgencpsychiatry.com` to the project and promote to production.

## Pre-launch checks on the protected preview

1. Signed out: `/`, `/workspace`, `/agreement`, `/mockups`, `/reporting` show the sign-in page or
   redirect to `/`; `/api/state`, `/documents/agreement.pdf`, `/previews/owner-01.webp` return 401.
2. **No static file exposure:** `/index.html`, `/server.py`, `/tasks.json`, `/agreement.html`,
   `/previews/client-01.webp` must not return file contents while signed out (expect 401 or a
   redirect). Vercel's handling of loose root files with a Python entrypoint is not documented
   precisely; this check decides it.
3. Sign in as each role; the session survives several minutes and new instances; sign out ends it.
4. Owner opens `/documents/owner-mockups.pdf` (≈20 MB) and the client opens
   `/documents/client-mockups.pdf`: both must load completely (streaming check).
5. Send chat messages both ways: history, timestamps, auto-scroll and the email alert arrive.
6. Complete a reporting entry; confirm client cannot edit owner fields (403).
7. Agreement page: embedded PDF renders; verification code email arrives.
8. `curl -H "Authorization: Bearer <CRON_SECRET>" https://<preview>/api/cron/daily` returns
   `{"ok": true, ...}`; without the header it returns 404.
9. Response headers include `Strict-Transport-Security`, `Content-Security-Policy` (pages),
   `X-Robots-Tag`, and the cookie is `__Host-feltus_session` with `Secure; HttpOnly; SameSite=Strict`.

## Test results (2026-12-07, branch `vercel-staging`)

| Suite | Tests | Result |
| --- | --- | --- |
| PostgreSQL 17.12 (local Docker, 127.0.0.1 only), run 1 / 2 / 3 | 47 | Pass / Pass / Pass |
| SQLite, development mode | 31 (16 PostgreSQL-only skipped) | Pass |
| SQLite, production mode | 31 (16 PostgreSQL-only skipped) | Pass |

Coverage: sign-in and roles; every route in `server.py` refusing signed-out access (discovered
automatically); sessions (hashing, expiry, logout, survival across new instances and an app
restart); login throttling; checklist, chat history, ordering, timestamps and alerts; reporting;
the full two-party signing flow; simultaneous requests (24 chat messages, 18 checklist updates,
10 logins, 6 address submissions, 6 code requests, 8 wrong codes, 6 correct codes, both parties
signing at once); audit-chain integrity and tamper detection; migration of synthetic SQLite data;
a database outage (fails closed, then reconnects); cold start without database access; schema
creation by 8 simultaneous cold starts. All data, passwords and keys in the tests are generated.

Failures found and fixed during PostgreSQL testing:
1. Test connections to the local container failed because the app requires TLS on Vercel. The test
   now uses `sslmode=disable` for a localhost database only, and the app refuses weak `sslmode`
   values for remote databases.
2. Importing the app loaded the agreement PDF from the database four times; with a slow or
   unreachable database a cold start could wait 40 s. The PDF is now loaded on first use.

## Tests

```powershell
py -3.12 -m unittest discover -s tests -v
```

```powershell
$env:FELTUS_TEST_MODE = "production"; py -3.12 -m unittest discover -s tests -v; Remove-Item Env:FELTUS_TEST_MODE
```

Against Postgres (a **throwaway** database: the suite drops and recreates the workspace tables,
and `tests/test_postgres.py` adds concurrency, signing-race, migration and restart tests):

```powershell
docker run -d --name feltus-pg-test -p 127.0.0.1:55432:5432 -e POSTGRES_USER=feltus_test -e POSTGRES_PASSWORD=<generated> -e POSTGRES_DB=feltus_test postgres:17-alpine
```

```powershell
$env:FELTUS_TEST_DATABASE_URL = "postgresql://feltus_test:<generated>@127.0.0.1:55432/feltus_test"; $env:FELTUS_TEST_DOCKER_CONTAINER = "feltus-pg-test"; py -3.12 -m unittest discover -s tests -v
```

`FELTUS_TEST_DOCKER_CONTAINER` enables the test that stops and restarts the database container.

The suite uses generated passwords, keys and documents and never sends email.
