FELTUS LABS V10 · PROFESSIONAL MOBILE WORKSPACE
==================================================

This is the V9 application with a redesigned mobile experience.
Features: black-and-violet responsive mobile UI, fixed five-tab navigation,
horizontal week selector, touch-friendly expandable tasks, improved chat,
contract review/sign experience, aggregate reporting, and private swipeable
owner/client product preview galleries. No changes to existing API or database.

INSTALL / UPGRADE
1. Stop V9 or older server with Ctrl+C.
2. Back up workspace.sqlite3 and .feltus-signing-audit-key.
3. Extract V10 files into your existing project directory using Expand-Archive -Force.
4. Keep credentials in environment variables; use your existing start_local.ps1.
5. Install dependencies: py -m pip install -r requirements.txt
6. Run: .\start_local.ps1  (or py server.py with environment variables configured)
7. Open http://127.0.0.1:8080 on the Windows PC running the server

IMPORTANT SECURITY
This remains a local development prototype; do not expose port 8080 to the
internet, and do not use with PHI. The service binds to loopback by default.
A phone on a different device cannot access 127.0.0.1 on your PC. Remote
client access requires production hosting, HTTPS, authentication hardening,
secure secrets, and an independent legal/security review of signing.

FELTUS LABS | Implementation Workspace V9 - new agreement issuance, chat email alerts, manual reporting
=================================================================

SECURITY FIRST
- Never paste your Resend API key into email, chat, HTML, GitHub or source files.
- If an API key was exposed in a conversation, revoke it in the Resend dashboard
  and create a new key. This ZIP never contains an API key.
- Use only de-identified marketing/workflow data. Never submit patient information.
- This is a LOCAL PROTOTYPE, not a deployed or certified e-signature platform.

UPGRADING FROM V8 (Windows PowerShell)
1. Stop the old Python server with Ctrl+C.
2. Back up both workspace.sqlite3 AND .feltus-signing-audit-key (if present).
   The audit key is separate from the database and is needed to verify audit
   history after an upgrade. Keep both files private and safely backed up.
3. Extract this V9 ZIP over the existing project folder. The ZIP does not
   include a database or an audit key, and does not overwrite previous data.
4. Run: py -m pip install -r requirements.txt
5. Start with: .\start_local.ps1
   This prompts for owner, client and (optionally) a NEW Resend API key.
   Or set the environment variables shown below and run py server.py.

RESEND EMAIL TRANSPORT (recommended for signature verification)
- In Resend, add feltuslabs.com (or your selected sending domain) and complete
  DNS verification. Verify that Resend shows the domain as active/verified.
- Choose a FROM address under that exact verified domain, for example:
      FELTUS LABS <notifications@feltuslabs.com>
- Set these environment variables only in your running PowerShell session:
      $key = Read-Host 'New Resend API key' -AsSecureString
      $env:RESEND_API_KEY = [System.Net.NetworkCredential]::new('', $key).Password
      $env:RESEND_FROM = 'FELTUS LABS <notifications@feltuslabs.com>'
  The address above is an example; only use it if the domain has been verified.
- Resend's onboarding@resend.dev address is restricted to tests to your own
  Resend account email. It will not deliver to Micah unless domain verified.
- Do NOT enter the exposed API key you previously sent into chat: rotate it.
- If Resend isn't configured, the app can use SMTP_HOST, SMTP_USER,
  SMTP_PASSWORD, SMTP_PORT and SMTP_FROM instead; signature verification
  remains disabled until an authorized mail transport is configured.
- The app requires an email acceptance response before storing a verification
  code; actual inbox delivery cannot be confirmed automatically.

APPLICATION ROUTES
  http://127.0.0.1:8080/            Branded login page
  http://127.0.0.1:8080/workspace    Weekly project checklist + messages
  http://127.0.0.1:8080/agreement    Review Contract, then Sign Contract
  http://127.0.0.1:8080/mockups      Owner and read-only client mockups
  http://127.0.0.1:8080/reporting    Manual Headway/Zocdoc aggregate reporting

SIGNING ORDER / CONTRACT REISSUANCE
1. Earlier signed records remain archived. V9 uses a new issuance and does not
   erase or overwrite prior signatures.
2. Micah prepares his clinic business address, locking the agreement text.
3. EITHER Kym or Micah may review all six pages and sign first, using password,
   verified email code, and explicit legal consent.
4. Micah's actual signing date in America/Chicago becomes the effective date,
   regardless of which party signs first. Kym's timestamp is independent.
5. After both parties sign, the final seven-page PDF and audit history are
   sealed and available to both. Never prefill or backdate a signature.

CHAT MESSAGE EMAIL ALERTS
- Every new project message queues an email alert to the OTHER party ONLY.
- The email contains no message text or clinical data, only a generic notice.
- Alerts require a configured and working Resend/SMTP sender. Messages still
  save and appear in-app without email setup. The local server must be running.
- This is not a public messaging host; Micah cannot access localhost remotely.

MANUAL HEADWAY & ZOCDOC REPORTING
- Enter public Headway provider profile link, covered states/services, and
  30/60/90-day aggregate booked, confirmed, completed, canceled, no-show totals.
- Enter Zocdoc spend and aggregate bookings for the SAME reporting period.
- The app stores append-only reporting snapshots and shows them to both users.
- No patient details, calendar imports, private scheduling URLs, patient lists,
  or automatic source/keyword attribution. Manual aggregates are unverified.

NOTES AND LIMITATIONS
- Each OTP expires after 10 minutes, with at most 5 attempts and 60 seconds
  between code requests; the app never prints a code in the browser or logs.
- The client can access ONLY the four-page read-only client presentation;
  the 10-screen owner presentation is restricted to the owner account.
- The owner sees both mockup libraries. Mockup figures are demonstration data.
- When both parties sign, the application preserves the executed PDF and
  an HMAC-linked audit log. Keep the secret audit key backed up separately.
- Existing V6/V7 signed agreements cannot be silently overwritten by V8.
- The server listens only on loopback and is not reachable from the internet.
  Do not expose it to public networks; production use needs HTTPS, strong
  authentication, secure backups and independent legal/security review.
- Resend API configuration applies to task reminders as well as signing.
  Owner receives due-today incomplete tasks, while client receives ONLY
  due-today incomplete client tasks. The scheduler runs only while server is on.
