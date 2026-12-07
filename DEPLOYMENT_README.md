# FELTUS LABS – Render deployment preparation

## Current status
Source code only; nothing has been deployed by adding these files.
**Requires an approved paid Render starter web service with a 1 GB persistent disk.** Check Render's current pricing before approving.

## Why the patch is necessary
- Restores three missing agreement Python modules.
- Uses Render's public port/host only in production mode.
- Moves private SQLite records to `/var/data`.
- Allows private contract and presentation files to live at `/var/data/documents`, never in GitHub.
- Uses HTTPS-only session cookies, response security headers and same-origin POST checks in production.
- Refuses to activate production without a signing audit secret.
- Returns 503 (instead of crashing) until confidential PDF documents have been securely installed.

## GitHub update
Extract these files into a local clone of https://github.com/kymfeltus-oss/checklist. Review changes, then commit and push `main`.
Do NOT upload any source contracts, signed PDFs, account passwords, credentials, SQLite files, or audit keys to GitHub.

## Render
Use Render Blueprint from repository `main` after `render.yaml` is pushed. Review paid monthly charges before applying.
Set **OWNER_PASSWORD**, **CLIENT_PASSWORD**, **SIGNING_AUDIT_KEY** securely in the Render environment; use distinct strong passwords and preserve the signing audit key. For email OTP and alerts, set verified **RESEND_API_KEY** and **RESEND_FROM** as private values. Never commit them.

## Private document migration (mandatory)
Privately transfer the three source PDFs to the service's persistent disk at `/var/data/documents`:
- agreement.pdf
- mockups.pdf
- client-mockups.pdf
Use Render's supported SSH/SCP or disk-backed file transfer workflow after configuring disk and access; restart the service to load the source agreement. A previously signed database also requires the ORIGINAL matching audit key for accurate verification; do not fabricate migrated signatures.

## Additional production review
This patch fixes startup/configuration blockers, **not** every production security requirement. Before inviting Micah to sign, obtain independent security/legal review covering authentication, rate limiting, vulnerability testing, back-ups/restore drills, signature audit retention and document integrity. This workspace must never collect patient PHI.
