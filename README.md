# FELTUS LABS — Implementation Workspace

Responsive owner/client project workspace with checklist, messaging, manual aggregate reporting, private mockup viewing, and two-party contract signing. This version combines the **V10 mobile UI** with the **V11 agreement page**.

## Local setup

Requires Python and the source agreement/mockup PDFs stored **privately**, outside version control.

1. Install Python requirements: `py -m pip install -r requirements.txt`
2. Restore `documents/agreement.pdf`, `documents/mockups.pdf`, and `documents/client-mockups.pdf` locally from the original application package. Never commit these files to the public repository.
3. Run `./start_local.ps1` in PowerShell to provide the two login passwords and optionally configure Resend email delivery.
4. Open `http://127.0.0.1:8080`.

Run the tests with `py -3.12 -m unittest discover -s tests -v`.

## Vercel

The same code runs on Vercel with Postgres storage, database sessions and Vercel Cron. See
[VERCEL_DEPLOYMENT.md](VERCEL_DEPLOYMENT.md) for setup, blockers and pre-launch checks. Nothing
has been deployed. `render.yaml` and `DEPLOYMENT_README.md` describe the earlier Render option.

## Security

This is a local prototype, **not production-ready**. The application should not be publicly hosted without authentication, secret management, server security and independent review of electronic-signature practices. Do not enter patient information or protected health information.

**Never commit:** the signing audit key, SQLite database, executed agreements, credentials, or API keys. Git ignores them by default, but always check `git status` before pushing. Rotate any credentials previously shared.

The source code and mockup preview images included in this archive reflect the previously approved application; sample performance figures are illustrative.
