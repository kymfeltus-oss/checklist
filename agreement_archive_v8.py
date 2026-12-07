"""FELTUS locally hosted agreement workflow v8.

Not a certificate-based signing or identity-proofing service. Verified Resend or
TLS SMTP delivery is required for possession checks. Never use with PHI.
"""
import datetime as dt
import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path
from zoneinfo import ZoneInfo

import fitz
import agreement_legacy as legacy
import agreement_v7 as old
import mail_transport
import private_documents

ROOT = Path(__file__).resolve().parent
SOURCE = b''
VERSION = ''


def _bind(source=None):
    """Load the private source agreement (Postgres in production, ./documents locally)."""
    global SOURCE, VERSION
    SOURCE = private_documents.initial('agreement.pdf') if source is None else source
    VERSION = hashlib.sha256(SOURCE + b'|v8-email-otp-review-signature-audit').hexdigest()


_bind()
CENTRAL = ZoneInfo('America/Chicago')
NAMES = {'client': 'Micah Craig', 'owner': 'Kym Feltus'}
EMAIL = {'client': 'mrgencpsychiatry@gmail.com', 'owner': 'kymfeltus@gmail.com'}
CONSENT = ("I have reviewed the complete Digital Marketing & Patient Acquisition Services "
           "Agreement, including Exhibit A. I agree to use electronic records and "
           "signatures, and I intend my typed name and verified signing action to "
           "constitute my legally binding electronic signature. I understand the "
           "effective date is the Central Time date of the client signature.")
EFFECTIVE = 'Effective date: ____________________ (the "Effective Date")'
ADDRESS = 'Principal business address: __________________________________________ ("Client")'
SIGNATURE = 'Signature: __________________________________________'
DATE = 'Date: ______________________________________________'
CHALLENGE_TTL = 10 * 60
MAX_ATTEMPTS = 5


def digest(data):
    return hashlib.sha256(data).hexdigest()


def utc_now():
    return dt.datetime.now(dt.timezone.utc)


def central(value):
    return dt.datetime.fromisoformat(value).astimezone(CENTRAL)


def friendly(value):
    return central(value).strftime('%B %d, %Y at %I:%M:%S %p %Z')


def signing_secret():
    # Stored OUTSIDE the database, allowing tampering with database alone to be detected.
    # Operators must protect and back up this file separately from the SQLite database.
    supplied = os.getenv('SIGNING_AUDIT_KEY', '')
    if supplied:
        if len(supplied) < 32:
            raise RuntimeError('SIGNING_AUDIT_KEY must be at least 32 characters.')
        return supplied.encode()
    if os.getenv('VERCEL') or os.getenv('DATABASE_URL') or os.getenv('POSTGRES_URL'):
        raise RuntimeError('SIGNING_AUDIT_KEY must be configured as a secret environment variable.')
    p = Path(os.getenv('FELTUS_DATA_DIR', str(ROOT))) / '.feltus-signing-audit-key'
    if not p.exists():
        value = secrets.token_urlsafe(48)
        try:
            fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.write(value)
        except FileExistsError:
            pass
    return p.read_text(encoding='utf-8').strip().encode()


def hmac_value(*parts):
    text = '|'.join(str(x) for x in parts)
    return hmac.new(signing_secret(), text.encode(), hashlib.sha256).hexdigest()


def init(c):
    c.execute('CREATE TABLE IF NOT EXISTS agreement_v8 (version TEXT PRIMARY KEY, address TEXT NOT NULL, prepared_pdf BLOB NOT NULL, created_utc TEXT NOT NULL)')
    c.execute('CREATE TABLE IF NOT EXISTS agreement_reviews_v8 (version TEXT, role TEXT, doc_sha TEXT, reviewed_utc TEXT, PRIMARY KEY(version,role))')
    c.execute('''CREATE TABLE IF NOT EXISTS agreement_codes_v8
        (version TEXT, role TEXT, doc_sha TEXT, code_hash TEXT, created_utc TEXT,
        expires_utc TEXT, attempts INTEGER, PRIMARY KEY(version,role))''')
    c.execute('''CREATE TABLE IF NOT EXISTS agreement_signatures_v8
        (version TEXT, role TEXT, name TEXT, email TEXT, signed_utc TEXT,
        doc_sha TEXT, consent TEXT, remote_addr TEXT, user_agent TEXT,
        review_utc TEXT, otp_utc TEXT, PRIMARY KEY(version,role))''')
    c.execute('CREATE TABLE IF NOT EXISTS agreement_client_preview_v8 (version TEXT PRIMARY KEY, pdf BLOB NOT NULL, sha256 TEXT NOT NULL)')
    c.execute('''CREATE TABLE IF NOT EXISTS agreement_final_v8
        (version TEXT PRIMARY KEY, pdf BLOB NOT NULL, sha256 TEXT NOT NULL, completed_utc TEXT NOT NULL)''')
    c.execute('''CREATE TABLE IF NOT EXISTS agreement_events_v8
        (id INTEGER PRIMARY KEY AUTOINCREMENT, version TEXT, at_utc TEXT, event TEXT,
        role TEXT, detail TEXT, prev_hmac TEXT, event_hmac TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS agreement_delivery_v8
        (version TEXT, recipient TEXT, status TEXT, attempted_utc TEXT, message TEXT,
        PRIMARY KEY(version,recipient))''')


def events(c, name, role, detail):
    init(c)
    at = utc_now().isoformat()
    prev = c.execute('SELECT event_hmac FROM agreement_events_v8 ORDER BY id DESC LIMIT 1').fetchone()
    prior = prev[0] if prev else 'GENESIS'
    value = json.dumps(detail, sort_keys=True, separators=(',', ':'))
    tag = hmac_value(VERSION, at, name, role, value, prior)
    c.execute('INSERT INTO agreement_events_v8(version,at_utc,event,role,detail,prev_hmac,event_hmac) VALUES(?,?,?,?,?,?,?)',
              (VERSION, at, name, role, value, prior, tag))
    return tag


def audit_valid(c):
    init(c)
    prev = 'GENESIS'
    for version, at, action, role, detail, prior, tag in c.execute('SELECT version,at_utc,event,role,detail,prev_hmac,event_hmac FROM agreement_events_v8 ORDER BY id'):
        if prior != prev or not hmac.compare_digest(hmac_value(version, at, action, role, detail, prior), tag):
            return False
        prev = tag
    return True


def raw(c):
    init(c)
    row = c.execute('SELECT address,prepared_pdf FROM agreement_v8 WHERE version=?', (VERSION,)).fetchone()
    sigs = [dict(zip(('role', 'name', 'email', 'signed_utc', 'doc_sha', 'consent', 'remote_addr', 'user_agent', 'review_utc', 'otp_utc'), x))
            for x in c.execute('SELECT role,name,email,signed_utc,doc_sha,consent,remote_addr,user_agent,review_utc,otp_utc FROM agreement_signatures_v8 WHERE version=? ORDER BY signed_utc', (VERSION,))]
    final = c.execute('SELECT pdf,sha256 FROM agreement_final_v8 WHERE version=?', (VERSION,)).fetchone()
    return row, sigs, final


def previous_signed(c):
    old.init(c)
    v7 = c.execute('SELECT role FROM signatures_v7 LIMIT 1').fetchone()
    return bool(v7) or bool(legacy.record(c)[1])


def effective(sigs):
    client = next((x for x in sigs if x['role'] == 'client'), None)
    return central(client['signed_utc']).date().isoformat() if client else ''


def replace(page, needle, value, font=9):
    rs = page.search_for(needle)
    if not rs:
        raise ValueError('Could not locate agreement field: ' + needle[:30])
    r = rs[0]
    # The existing document uses text placement that leaves enough room for this field.
    page.add_redact_annot(r, fill=(1,1,1))
    page.apply_redactions(images=0, graphics=0)
    box = fitz.Rect(r.x0, r.y0, min(page.rect.width-36, 570), r.y1+3)
    if page.insert_textbox(box, value, fontsize=font, fontname='helv', color=(.11,.10,.18)) < 0:
        raise ValueError('Agreement replacement does not fit: ' + value[:50])


def prepared_document(address):
    p = fitz.open(stream=SOURCE, filetype='pdf')
    replace(p[0], ADDRESS, 'Principal business address: ' + address + ' ("Client")', 9)
    result = p.tobytes(garbage=4, deflate=True)
    p.close()
    return result


def replace_at(page, rect, value, font=9):
    r=fitz.Rect(rect)
    page.add_redact_annot(r, fill=(1,1,1))
    page.apply_redactions(images=0,graphics=0)
    box=fitz.Rect(r.x0,r.y0,min(page.rect.width-36,570),r.y1+3)
    if page.insert_textbox(box,value,fontsize=font,fontname='helv',color=(.11,.10,.18))<0:
        raise ValueError('Agreement signature text does not fit')


def render_signatures(source, sigs, add_audit):
    p=fitz.open(stream=source,filetype='pdf')
    eff=effective(sigs)
    if eff:
        cl=next(s for s in sigs if s['role']=='client')
        replace(p[0],EFFECTIVE,'Effective date: '+eff+' (client signed '+friendly(cl['signed_utc'])+')',8)
    page=p[5]
    sign_rects=page.search_for(SIGNATURE);date_rects=page.search_for(DATE)
    for s in sigs:
        idx=0 if s['role']=='owner' else 1
        replace_at(page,sign_rects[idx],'Signature: '+s['name']+' (electronically signed)')
        replace_at(page,date_rects[idx],'Date: '+friendly(s['signed_utc']),8.5)
    if add_audit:
        page=p.new_page(width=612,height=792)
        page.insert_text((52,65),'Electronic Signature & Verification Record',fontsize=19,fontname='hebo',color=(.24,.14,.43))
        page.insert_text((52,92),'FELTUS LABS / M.R.-Gen-C Psychiatry',fontsize=10)
        page.insert_text((52,116),'Agreement effective date: '+eff+' (Central Time)',fontsize=11)
        for i,s in enumerate(sigs):
            y=149+i*228
            page.insert_text((52,y),s['role'].upper()+'  |  '+s['name'],fontsize=13,fontname='hebo')
            page.insert_text((52,y+22),'Email verified: '+s['email'],fontsize=10)
            page.insert_text((52,y+38),'Signed: '+friendly(s['signed_utc']),fontsize=10)
            page.insert_text((52,y+54),'UTC: '+s['signed_utc'],fontsize=8)
            page.insert_text((52,y+70),'Reviewed document SHA-256:',fontsize=9)
            page.insert_text((52,y+84),s['doc_sha'],fontsize=8,fontname='cour')
            page.insert_text((52,y+102),'IP address: '+s['remote_addr'][:60],fontsize=9)
            page.insert_text((52,y+117),'User agent: '+s['user_agent'][:72],fontsize=8)
            page.insert_text((52,y+133),'Email verification completed: '+s['otp_utc'],fontsize=8)
            page.insert_textbox(fitz.Rect(52,y+150,556,y+214),s['consent'],fontsize=9.3)
        page.insert_textbox(fitz.Rect(52,646,555,706),
             'Both parties electronically agreed to use typed signatures after email code verification and password re-confirmation. This record is not a certificate-based digital signature.',fontsize=10)
    b=p.tobytes(garbage=4,deflate=True)
    p.close()
    return b


def doc_for_review(c,row,sigs,final):
    if final:
        return final[0]
    if not row:
        return SOURCE
    if sigs:
        saved=c.execute('SELECT pdf,sha256 FROM agreement_client_preview_v8 WHERE version=?',(VERSION,)).fetchone()
        if not saved or digest(saved[0])!=saved[1]:raise ValueError('Client-signed preview missing or modified.')
        return saved[0]
    return row[1]


def mail_configured():
    return mail_transport.configured()


def smtp_send(recipient, subject, content, pdf=None):
    """Compatibility name retained for local unit tests; uses Resend or SMTP."""
    return mail_transport.send_email(recipient, subject, content, pdf)


def status(c,role):
    row,sigs,final=raw(c)
    rev=c.execute('SELECT doc_sha,reviewed_utc FROM agreement_reviews_v8 WHERE version=? AND role=?',(VERSION,role)).fetchone()
    challenge=c.execute('SELECT expires_utc FROM agreement_codes_v8 WHERE version=? AND role=?',(VERSION,role)).fetchone()
    doc=doc_for_review(c,row,sigs,final)
    sh=digest(doc)
    history=[{'role':s['role'],'name':s['name'],'signed_utc':s['signed_utc'],'email':s['email']} for s in sigs]
    deliver=[dict(zip(('recipient','status','attempted_utc','message'),x)) for x in c.execute('SELECT recipient,status,attempted_utc,message FROM agreement_delivery_v8 WHERE version=?',(VERSION,))]
    old.init(c)
    prior_v7=bool(c.execute('SELECT 1 FROM signatures_v7 LIMIT 1').fetchone())
    return {'role':role,'name':NAMES[role],'email':EMAIL[role], 'client_address':row[0] if row else '',
      'prepared':bool(row),'signed':len(sigs)==2,'signatures':history,'effective':effective(sigs),
      'legacy_signatures':previous_signed(c),'prior_link':'/documents/prior-v7.pdf' if prior_v7 else '/documents/legacy-agreement.pdf','doc_sha':sh,'reviewed':bool(rev and rev[0]==sh),
      'reviewed_utc':rev[1] if rev and rev[0]==sh else None,
      'otp_pending':bool(challenge and dt.datetime.fromisoformat(challenge[0])>utc_now()),
      'mail_ready':mail_configured(),'delivery':deliver, 'audit_valid':audit_valid(c),
      'consent':CONSENT,'has_final':bool(final)}


def prepare(c,role,data,metadata):
    if role!='client':raise PermissionError('Only Micah can provide the client business address.')
    if previous_signed(c):raise ValueError('A previous agreement has signatures; do not replace it.')
    row,sigs,final=raw(c)
    if row or sigs or final:raise ValueError('Agreement already prepared and locked.')
    address=data.get('address','').strip()
    if not 3<=len(address)<=90 or any(ord(ch)<32 or ord(ch)>126 for ch in address):
        raise ValueError('Enter the complete business address on one line (3–90 characters).')
    b=prepared_document(address)
    c.execute('INSERT INTO agreement_v8 VALUES(?,?,?,?)',(VERSION,address,b,utc_now().isoformat()))
    events(c,'agreement_prepared',role,{'business_address':address, **metadata})
    return status(c,role)


def reviewed(c,role,data,metadata):
    row,sigs,final=raw(c)
    if not row:raise ValueError('Micah needs to enter the business address first.')
    sha=digest(doc_for_review(c,row,sigs,final))
    if data.get('doc_sha')!=sha or data.get('confirmed') is not True:
        raise ValueError('Please open the current PDF and confirm that you reviewed all six agreement pages.')
    timestamp=utc_now().isoformat()
    c.execute('INSERT OR REPLACE INTO agreement_reviews_v8 VALUES(?,?,?,?)',(VERSION,role,sha,timestamp))
    events(c,'agreement_reviewed',role,{'document_sha':sha, **metadata})
    return status(c,role)


def otp(c,role,data,metadata):
    if not mail_configured():raise ValueError('Email verification is not configured. Signing requires Resend or SMTP.')
    if previous_signed(c):raise ValueError('A prior agreement has signatures; review the existing record.')
    row,sigs,final=raw(c)
    if not row or final:raise ValueError('No open agreement is available for signing.')
    if any(s['role']==role for s in sigs):raise ValueError('You have already signed.')
    if role=='owner' and not effective(sigs):raise ValueError('Micah must sign first.')
    sha=digest(doc_for_review(c,row,sigs,final))
    rev=c.execute('SELECT doc_sha FROM agreement_reviews_v8 WHERE version=? AND role=?',(VERSION,role)).fetchone()
    if not rev or rev[0]!=sha or data.get('doc_sha')!=sha:
        raise ValueError('Open Review Contract and confirm the current agreement first.')
    name=data.get('name','').strip()
    if name!=NAMES[role] or data.get('consent') is not True:
        raise ValueError('Confirm your exact name and electronic signature consent.')
    actual=os.getenv(role.upper()+'_PASSWORD','')
    password=data.get('password','')
    if not actual or not isinstance(password,str) or not hmac.compare_digest(actual.encode(),password.encode()):
        raise PermissionError('Incorrect password.')
    # Rate-limit resend requests: one per 60 seconds, even on failure to deliver.
    last=c.execute('SELECT created_utc FROM agreement_codes_v8 WHERE version=? AND role=?',(VERSION,role)).fetchone()
    if last and (utc_now()-dt.datetime.fromisoformat(last[0])).total_seconds()<60:
        raise ValueError('Please wait one minute before requesting another verification code.')
    code=f'{secrets.randbelow(1000000):06d}'
    now=utc_now()
    expires=now+dt.timedelta(seconds=CHALLENGE_TTL)
    chash=hmac_value(VERSION,role,sha,code)
    # Email must succeed before recording usable verification token; no codes displayed locally.
    smtp_send(EMAIL[role],'FELTUS LABS | Signature verification code',
       'Your verification code is '+code+'\n\nThis code expires in 10 minutes. It authorizes your electronic signature on the FELTUS services agreement. Do not forward it. If you did not request this, contact the other party. No patient data is included.')
    c.execute('INSERT OR REPLACE INTO agreement_codes_v8 VALUES(?,?,?,?,?,?,?)',
              (VERSION,role,sha,chash,now.isoformat(),expires.isoformat(),0))
    events(c,'verification_code_delivered',role,{'email':EMAIL[role], 'document_sha':sha, **metadata})
    return status(c,role)


def sign(c,role,data,metadata):
    if previous_signed(c):raise ValueError('A previous agreement is signed; do not replace it.')
    row,sigs,final=raw(c)
    if not row or final:raise ValueError('Agreement is not available for signing.')
    if any(s['role']==role for s in sigs):raise ValueError('You already signed.')
    if role=='owner' and not effective(sigs):raise ValueError('Micah must sign first.')
    sha=digest(doc_for_review(c,row,sigs,final))
    reviewed_row=c.execute('SELECT doc_sha,reviewed_utc FROM agreement_reviews_v8 WHERE version=? AND role=?',(VERSION,role)).fetchone()
    if not reviewed_row or reviewed_row[0]!=sha:
        raise ValueError('Review the current agreement before signing.')
    challenge=c.execute('SELECT doc_sha,code_hash,expires_utc,attempts FROM agreement_codes_v8 WHERE version=? AND role=?',(VERSION,role)).fetchone()
    if not challenge:raise ValueError('Request an email verification code first.')
    csha,code_hash,expires,attempts=challenge
    if attempts>=MAX_ATTEMPTS:raise ValueError('Too many incorrect codes. Request a new one.')
    if utc_now()>dt.datetime.fromisoformat(expires) or csha!=sha:
        raise ValueError('Verification code expired or the agreement changed. Request a new code.')
    code=data.get('code','')
    if not isinstance(code,str) or len(code)!=6 or not code.isdigit() or not hmac.compare_digest(hmac_value(VERSION,role,sha,code),code_hash):
        c.execute('UPDATE agreement_codes_v8 SET attempts=attempts+1 WHERE version=? AND role=?',(VERSION,role))
        events(c,'incorrect_verification_code',role,{'attempt':attempts+1,**metadata})
        # Commit failed attempts on server even though request reports 400.
        return None
    signed=utc_now().isoformat()
    c.execute('INSERT INTO agreement_signatures_v8 VALUES(?,?,?,?,?,?,?,?,?,?,?)',
              (VERSION,role,NAMES[role],EMAIL[role],signed,sha,CONSENT,metadata.get('remote_addr',''),metadata.get('user_agent',''),reviewed_row[1],signed))
    c.execute('DELETE FROM agreement_codes_v8 WHERE version=? AND role=?',(VERSION,role))
    events(c,'signature_recorded',role,{'document_sha':sha,'email':EMAIL[role], 'signed_utc':signed, **metadata})
    row,new_sigs,_=raw(c)
    if len(new_sigs)==1:
        partial=render_signatures(row[1],new_sigs,False)
        c.execute('INSERT INTO agreement_client_preview_v8 VALUES(?,?,?)',(VERSION,partial,digest(partial)))
    if len(new_sigs)==2:
        executed=render_signatures(row[1],new_sigs,True)
        sha_final=digest(executed)
        c.execute('INSERT INTO agreement_final_v8 VALUES(?,?,?,?)',(VERSION,executed,sha_final,signed))
        events(c,'agreement_executed',role,{'final_sha':sha_final,'effective':effective(new_sigs)})
    return status(c,role)


def final_integrity(c):
    row,sigs,final=raw(c)
    if final:
        execution_event=c.execute("SELECT detail FROM agreement_events_v8 WHERE version=? AND event='agreement_executed' ORDER BY id DESC LIMIT 1",(VERSION,)).fetchone()
        if not execution_event or (json.loads(execution_event[0]).get('final_sha') != final[1]) or digest(final[0])!=final[1] or not audit_valid(c):
            raise ValueError('Signed contract integrity verification failed; contact the owner.')
    return final


def pdf(c,executed=False):
    row,sigs,final=raw(c)
    if final:
        return final_integrity(c)[0]
    if executed:raise ValueError('Both parties must sign before the final PDF is available.')
    return doc_for_review(c,row,sigs,final)


def email_signed(c,skip_sent=True):
    final=final_integrity(c)
    if not final:raise ValueError('Agreement has not been signed by both parties.')
    if not mail_configured():raise ValueError('Email delivery is not configured; both parties can still download the signed PDF.')
    if not skip_sent:
        last=c.execute('SELECT MAX(attempted_utc) FROM agreement_delivery_v8 WHERE version=?',(VERSION,)).fetchone()[0]
        if last and (utc_now()-dt.datetime.fromisoformat(last)).total_seconds()<60:
            raise ValueError('Please wait one minute before sending another signed copy.')
    for role,address in EMAIL.items():
        previous=c.execute('SELECT status FROM agreement_delivery_v8 WHERE version=? AND recipient=?',(VERSION,address)).fetchone()
        if skip_sent and previous and previous[0]=='sent':continue
        try:
            smtp_send(address,'FELTUS LABS | Your fully executed services agreement',
            'Attached is the signed Digital Marketing & Patient Acquisition Services Agreement. Both parties retain access through the secure workspace. No patient records are included.',final[0])
            status_='sent';msg='Signed PDF emailed.'
        except Exception:
            status_='failed';msg='Delivery failed. Verify authorized email credentials and retry.'
        c.execute('INSERT OR REPLACE INTO agreement_delivery_v8 VALUES(?,?,?,?,?)',(VERSION,address,status_,utc_now().isoformat(),msg))
        events(c,'agreement_email_'+status_,role,{'recipient':address,'final_sha':final[1]})
    return {'delivery':status(c,'owner')['delivery']}
