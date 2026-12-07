import agreement
import agreement_legacy
import agreement_v7
import mail_transport
import secrets,http.cookies,os,json,sqlite3,base64,hmac,threading,time,datetime as dt,re,decimal
from urllib.parse import urlsplit
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from zoneinfo import ZoneInfo
ROOT=Path(__file__).resolve().parent; W=json.loads((ROOT/'tasks.json').read_text()); DATA=Path(os.getenv('FELTUS_DATA_DIR', str(ROOT))); DATA.mkdir(parents=True, exist_ok=True); DOCS=Path(os.getenv('FELTUS_DOCUMENTS_DIR', str(ROOT/'documents'))); DB=DATA/'workspace.sqlite3'; OWNER='kymfeltus@gmail.com'; CLIENT='mrgencpsychiatry@gmail.com'
PRODUCTION = os.getenv('FELTUS_PRODUCTION', '0') == '1'
PORT=int(os.getenv('PORT',os.getenv('FELTUS_PORT','8080')))
DEFAULT={'checks':{},'notes':{},'start':'','blockers':''}; LOCK=threading.RLock(); TZ=ZoneInfo('America/Chicago')
def db():
 c=sqlite3.connect(DB,timeout=15); c.execute('CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY, data TEXT)'); c.execute('INSERT OR IGNORE INTO state VALUES(1,?)',(json.dumps(DEFAULT),)); c.execute('CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, role TEXT, time TEXT, text TEXT)'); c.execute('CREATE TABLE IF NOT EXISTS sent (date TEXT, recipient TEXT, PRIMARY KEY(date,recipient))')
 c.execute('''CREATE TABLE IF NOT EXISTS message_alerts
 (message_id INTEGER PRIMARY KEY, recipient TEXT NOT NULL, status TEXT NOT NULL,
 attempts INTEGER NOT NULL DEFAULT 0, last_try_utc TEXT, note TEXT)''')
 c.execute('''CREATE TABLE IF NOT EXISTS performance_snapshots
 (id INTEGER PRIMARY KEY AUTOINCREMENT, period_days INTEGER NOT NULL, period_end TEXT NOT NULL,
 headway_url TEXT, states TEXT, services TEXT, booked INTEGER,
 confirmed INTEGER, completed INTEGER, canceled INTEGER,
 no_shows INTEGER, zocdoc_spend_cents INTEGER,
 zocdoc_bookings INTEGER, notes TEXT, submitted_role TEXT NOT NULL,
 submitted_utc TEXT NOT NULL)''')
 c.commit(); return c
def state(c):return json.loads(c.execute('SELECT data FROM state WHERE id=1').fetchone()[0])
def mail_ready():return mail_transport.configured()
def due(s,today):
 if not s['start']:return [],[]
 start=dt.date.fromisoformat(s['start']); all_tasks=[]; client=[]
 for i,w in enumerate(W[:4]):
  if start+dt.timedelta(days=w[2]-1)!=today:continue
  for k,role in enumerate(('owner','client')):
   for j,t in enumerate(w[3+k]):
    if not s['checks'].get(f'{i}-{role}-{j}'):
     line=f'Week {i+1} | {role.title()} | {t}';all_tasks.append(line)
     if role=='client':client.append(line)
 return all_tasks,client
def send(addr,items):
 mail_transport.send_email(addr, 'FELTUS LABS | Implementation tasks due today',
    'The following incomplete project tasks are due today:\n\n' + '\n'.join('- '+x for x in items) +
    '\n\nOpen the shared FELTUS workspace to review details. Do not reply with patient information.')

def reminders():
 while True:
  try:
   now=dt.datetime.now(TZ)
   if now.hour>=9 and mail_ready():
    with db() as c:
     a,b=due(state(c),now.date())
     for addr,items in ((OWNER,a),(CLIENT,b)):
      if items and not c.execute('SELECT 1 FROM sent WHERE date=? AND recipient=?',(str(now.date()),addr)).fetchone():
       send(addr,items);c.execute('INSERT INTO sent VALUES(?,?)',(str(now.date()),addr));c.commit()
  except Exception as e:print('Reminder error:',type(e).__name__,flush=True)
  time.sleep(60)
def message_alert_worker():
 """Sends generic opposite-party email alerts, not messages or sensitive content."""
 while True:
  try:
   if mail_ready():
    with LOCK,db() as c:
     pending=c.execute("SELECT message_id,recipient,attempts FROM message_alerts WHERE status='pending' AND attempts<3 ORDER BY message_id LIMIT 10").fetchall()
     for msg_id,addr,attempts in pending:
      c.execute("UPDATE message_alerts SET status='sending',attempts=attempts+1,last_try_utc=? WHERE message_id=?",(dt.datetime.now(dt.timezone.utc).isoformat(),msg_id))
      c.commit()
      try:
       mail_transport.send_email(addr,'FELTUS LABS | New project message',
         'A new message is waiting in your FELTUS LABS project workspace.\n\nSign in to view and reply. Do not send clinical or patient information through this workspace.\n\nThis is an automated project notification.')
       c.execute("UPDATE message_alerts SET status='sent',note='Provider accepted message' WHERE message_id=?",(msg_id,))
      except Exception:
       c.execute("UPDATE message_alerts SET status=?,note='Provider did not confirm delivery' WHERE message_id=?",('pending' if attempts<2 else 'failed',msg_id))
      c.commit()
  except Exception as e:print('Message alert worker:',type(e).__name__,flush=True)
  time.sleep(12)

def clean_reporting(data):
 if data.get('acknowledge') is not True:raise ValueError('Confirm aggregate-only reporting, without patient data.')
 days=data.get('period_days')
 if type(days) is not int or days not in (30,60,90):raise ValueError('Select 30, 60 or 90 days.')
 end=data.get('period_end','')
 try:
  chosen=dt.date.fromisoformat(end)
  if chosen>dt.datetime.now(TZ).date() or chosen<dt.date(2020,1,1):raise ValueError()
 except (TypeError,ValueError):raise ValueError('Enter a valid reporting end date (not in the future).')
 url=data.get('headway_url','').strip()
 if len(url)>1500:raise ValueError('Use at most five public Headway provider URLs.')
 urls=[item.strip() for item in url.splitlines() if item.strip()]
 if len(urls)>5:raise ValueError('Use at most five public Headway provider URLs.')
 for item in urls:
  parts=urlsplit(item)
  if parts.scheme!='https' or parts.netloc.lower() not in ('headway.co','www.headway.co') or not parts.path.startswith('/providers/') or parts.query or parts.fragment or len(item)>300:
   raise ValueError('Use only public https://headway.co/providers/... links, one per line; remove tokens and query strings.')
 url='\n'.join(urls)
 fields={}
 for key in ('states','services'):
  value=data.get(key,'').strip()
  if len(value)>200 or any(ord(ch)<32 for ch in value):raise ValueError('Keep states and services under 200 characters, without line breaks.')
  fields[key]=value
 for key in ('booked','confirmed','completed','canceled','no_shows','zocdoc_bookings'):
  val=data.get(key)
  if val is None or val=='':fields[key]=None;continue
  if type(val) is not int or val<0 or val>100000:raise ValueError('Enter a non-negative aggregate value or leave blank for '+key+'.')
  fields[key]=val
 amount=str(data.get('zocdoc_spend','')).strip()
 if amount=='':fields['zocdoc_spend_cents']=None
 else:
  try:
   dec=decimal.Decimal(amount)
   if not dec.is_finite() or dec<0 or dec>decimal.Decimal('500000') or dec!=dec.quantize(decimal.Decimal('0.01')):raise ValueError()
  except (decimal.InvalidOperation,ValueError):raise ValueError('Enter a valid Zocdoc spend amount in dollars, or leave blank if unavailable.')
  fields['zocdoc_spend_cents']=int(dec*100)
 note=data.get('notes','').strip()
 if len(note)>500 or any(ord(ch)<32 and ch!='\n' for ch in note):raise ValueError('Notes must be brief and non-clinical (500 characters max).')
 fields['notes']=note
 return (days,end,url,fields['states'],fields['services'],fields['booked'],fields['confirmed'],fields['completed'],fields['canceled'],fields['no_shows'],fields['zocdoc_spend_cents'],fields['zocdoc_bookings'],note)

SESSIONS={}
class Handler(BaseHTTPRequestHandler):
 def end_headers(self):
  self.send_header('X-Content-Type-Options','nosniff')
  self.send_header('X-Frame-Options','DENY')
  self.send_header('Referrer-Policy','no-referrer')
  self.send_header('Permissions-Policy','camera=(), microphone=(), geolocation=()')
  if PRODUCTION:self.send_header('Strict-Transport-Security','max-age=31536000; includeSubDomains')
  super().end_headers()
 def session_token(self):
  try:
   c=http.cookies.SimpleCookie(self.headers.get('Cookie',''));return c['feltus_session'].value
  except (KeyError,http.cookies.CookieError):return ''
 def session_role(self):
  with LOCK:
   token=self.session_token();entry=SESSIONS.get(token)
   if entry and entry[1]>time.monotonic():return entry[0]
   SESSIONS.pop(token,None);return None
 def role(self):
  r=self.session_role()
  if not r:self.respond({'error':'Sign in required'},401)
  return r
 def cookie_response(self,token,maxage):
  self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Cache-Control','no-store');self.send_header('Set-Cookie',f'feltus_session={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={maxage}' + ('; Secure' if PRODUCTION else ''));self.end_headers();self.wfile.write(b'{"ok":true}')
 def page(self,name):
  self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write((ROOT/name).read_bytes())
 def redirect(self,target):
  self.send_response(302);self.send_header('Location',target);self.send_header('Cache-Control','no-store');self.end_headers()
 def respond(self,obj,status=200):
  b=json.dumps(obj).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(b)
 def binary(self,b,name,download=False):
  self.send_response(200);self.send_header("Content-Type","application/pdf");self.send_header("Content-Length",str(len(b)));self.send_header("Content-Disposition",("attachment" if download else "inline")+'; filename="'+name+'"');self.send_header("Cache-Control","no-store");self.end_headers();self.wfile.write(b)
 def do_GET(self):
  self.path=self.path.split("?",1)[0]
  if self.path in ("/mobile.css","/mobile.js"):
   name=self.path[1:]
   body=(ROOT/name).read_bytes()
   self.send_response(200)
   self.send_header('Content-Type','text/css; charset=utf-8' if name.endswith('.css') else 'application/javascript; charset=utf-8')
   self.send_header('Content-Length',str(len(body)))
   self.send_header('Cache-Control','no-store')
   self.end_headers();self.wfile.write(body)
   return
  if self.path.startswith('/previews/'):
   role=self.role()
   if not role:return
   filename=self.path.split('/')[-1]
   if not re.fullmatch(r'(owner|client)-\d{2}\.webp',filename):return self.respond({'error':'Not found'},404)
   if filename.startswith('owner-') and role!='owner':return self.respond({'error':'Owner access required'},403)
   f=ROOT/'previews'/filename
   if not f.is_file():return self.respond({'error':'Not found'},404)
   body=f.read_bytes()
   self.send_response(200);self.send_header('Content-Type','image/webp');self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','private, no-store');self.end_headers();self.wfile.write(body)
   return
  if self.path in ("/agreement","/mockups","/reporting","/login","/login.html"):
   if self.path in ("/login","/login.html"):return self.redirect("/")
   return self.page(self.path[1:]+".html") if self.session_role() else self.redirect("/")
  if self.path=="/":
   return self.redirect("/workspace") if self.session_role() else self.page("login.html")
  if self.path in ("/workspace","/index.html"):
   return self.page("index.html") if self.session_role() else self.redirect("/")
  r=self.role()
  if not r:return
  with db() as c:
   if self.path.startswith('/api/agreement') or self.path.startswith('/documents/agreement') or self.path in ('/documents/signed.pdf','/documents/prior-v8.pdf','/documents/prior-v7.pdf','/documents/legacy-agreement.pdf'):
    if not agreement.SOURCE:return self.respond({'error':'Private agreement document is not installed. Contact FELTUS LABS.'},503)
   if self.path=='/api/agreement':return self.respond(agreement.status(c,r))
   if self.path in ('/documents/agreement.pdf','/documents/agreement-download.pdf','/documents/signed.pdf'):
    try:return self.binary(agreement.pdf(c,self.path.endswith('signed.pdf')), 'FELTUS-Signed-Agreement.pdf' if self.path.endswith('signed.pdf') else 'FELTUS-Agreement.pdf',self.path.endswith(('signed.pdf','download.pdf')))
    except ValueError as e:return self.respond({'error':str(e)},409)
   if self.path in ('/documents/mockups.pdf','/documents/mockups-download.pdf','/documents/owner-mockups.pdf','/documents/client-mockups.pdf','/documents/client-mockups-download.pdf','/documents/owner-mockups-download.pdf'):
    owner_view=self.path.startswith('/documents/owner-') or (self.path.startswith('/documents/mockups') and r=='owner')
    if owner_view and r!='owner':return self.respond({'error':'Owner access required'},403)
    name='mockups.pdf' if owner_view else 'client-mockups.pdf'
    file=DOCS/name
    if not file.is_file():return self.respond({'error':'Private mockup PDF not installed.'},503)
    return self.binary(file.read_bytes(),'FELTUS-Owner-Mockups.pdf' if owner_view else 'FELTUS-Client-Mockups.pdf',self.path.endswith('download.pdf'))
   if self.path=='/documents/prior-v8.pdf':
    try:
     archived=agreement.agreement_archive_v8 if hasattr(agreement,'agreement_archive_v8') else None
     if archived is None:
      import agreement_archive_v8 as archived
     row,sigs,final=archived.raw(c)
     if not sigs:return self.respond({'error':'No prior V8 signature record'},404)
     return self.binary(archived.pdf(c,bool(final)),'FELTUS-Prior-V8-Agreement.pdf',True)
    except ValueError as e:return self.respond({'error':str(e)},409)
   if self.path=='/documents/prior-v7.pdf':
    try:
     _,sigs=agreement_v7.record(c)
     if not sigs:return self.respond({'error':'No prior V7 signature record'},404)
     return self.binary(agreement_v7.pdf(c,len(sigs)==2),'FELTUS-Prior-V7-Agreement.pdf',True)
    except ValueError as e:return self.respond({'error':str(e)},409)
   if self.path=='/documents/legacy-agreement.pdf':
    try:
     _,sigs=agreement_legacy.record(c)
     if not sigs:return self.respond({'error':'No earlier signature record'},404)
     return self.binary(agreement_legacy.pdf(c,len(sigs)==2),'FELTUS-Prior-Agreement.pdf',True)
    except ValueError as e:return self.respond({'error':str(e)},409)
   if self.path=='/api/state':return self.respond({'role':r,'state':state(c),'mail':mail_ready()})
   if self.path=='/api/messages':return self.respond({'role':r,'email_notifications_available':mail_ready(),'messages':[dict(zip(('role','time','text'),x)) for x in c.execute('SELECT role,time,text FROM (SELECT * FROM messages ORDER BY id DESC LIMIT 500) ORDER BY id')]})
   if self.path=='/api/reporting':
    rows=c.execute('''SELECT id,period_days,period_end,headway_url,states,services,booked,confirmed,completed,canceled,no_shows,zocdoc_spend_cents,zocdoc_bookings,notes,submitted_role,submitted_utc FROM performance_snapshots ORDER BY id DESC LIMIT 24''').fetchall()
    keys=('id','period_days','period_end','headway_url','states','services','booked','confirmed','completed','canceled','no_shows','zocdoc_spend_cents','zocdoc_bookings','notes','submitted_role','submitted_utc')
    return self.respond({'role':r,'reports':[dict(zip(keys,row)) for row in rows]})
  self.respond({'error':'Not found'},404)
 def do_POST(self):
  allowed={f'http://127.0.0.1:{PORT}',f'http://localhost:{PORT}'}
  if PRODUCTION:
   allowed={f'https://{self.headers.get("Host","")}'}
   configured=os.getenv('FELTUS_PUBLIC_ORIGIN','').rstrip('/')
   if configured:allowed.add(configured)
  if self.headers.get('Origin') not in allowed and not (not PRODUCTION and self.headers.get('Origin') is None):return self.respond({'error':'Forbidden origin'},403)
  if self.path=='/api/login':
   try:
    if self.headers.get('Content-Type','').split(';')[0]!='application/json':return self.respond({'error':'JSON required'},415)
    n=int(self.headers.get('Content-Length',0));assert 0<n<=4096;d=json.loads(self.rfile.read(n));u=d['email'].strip().lower();p=d['password'];assert isinstance(p,str)
    for role,email in [('owner',OWNER),('client',CLIENT)]:
     pw=os.getenv(role.upper()+'_PASSWORD','')
     if pw and hmac.compare_digest(u.encode(),email.encode()) and hmac.compare_digest(p.encode(),pw.encode()):
      token=secrets.token_urlsafe(32)
      with LOCK:
       for key,val in list(SESSIONS.items()):
        if val[1]<=time.monotonic():SESSIONS.pop(key,None)
       SESSIONS.pop(self.session_token(),None);SESSIONS[token]=(role,time.monotonic()+43200)
      return self.cookie_response(token,43200)
    time.sleep(.4);return self.respond({'error':'Invalid credentials'},401)
   except (ValueError,KeyError,TypeError,AttributeError,AssertionError):return self.respond({'error':'Invalid request'},400)
  if self.path=='/api/logout':
   with LOCK:SESSIONS.pop(self.session_token(),None)
   return self.cookie_response('',0)
  r=self.role()
  if not r:return
  if self.headers.get('Content-Type','').split(';')[0]!='application/json':return self.respond({'error':'JSON required'},415)
  try:
   n=int(self.headers.get('Content-Length',0));assert 0<n<=20000;d=json.loads(self.rfile.read(n));assert isinstance(d,dict)
   with LOCK,db() as c:
    if self.path.startswith('/api/agreement/') and not agreement.SOURCE:return self.respond({'error':'Private agreement document is not installed.'},503)
    if self.path in ('/api/agreement/prepare','/api/agreement/reviewed','/api/agreement/request-code','/api/agreement/sign','/api/agreement/resend-signed'):
     meta={'remote_addr':self.client_address[0],'user_agent':self.headers.get('User-Agent','')[:250]}
     try:
      if self.path.endswith('/prepare'):result=agreement.prepare(c,r,d,meta)
      elif self.path.endswith('/reviewed'):result=agreement.reviewed(c,r,d,meta)
      elif self.path.endswith('/request-code'):result=agreement.otp(c,r,d,meta)
      elif self.path.endswith('/resend-signed'):
       if r!='owner':return self.respond({'error':'Owner access required'},403)
       result=agreement.email_signed(c,skip_sent=False)
      else:
       result=agreement.sign(c,r,d,meta)
       if result is None:
        c.commit() # record failed verification attempts rather than rolling them back
        return self.respond({'error':'Incorrect verification code. Check your email and try again.'},400)
      c.commit()
      if self.path.endswith('/sign') and result.get('signed'):
       try:
        agreement.email_signed(c)
        c.commit()
       except ValueError:
        pass # signing is valid even when email transport is unavailable
       result=agreement.status(c,r)
      return self.respond(result)
     except PermissionError as e:return self.respond({'error':str(e) or 'Forbidden'},403)
     except (ValueError,KeyError,TypeError,AttributeError) as e:return self.respond({'error':str(e)},400)
     except RuntimeError as e:return self.respond({'error':'Email verification is unavailable; no code was sent.'},503)
    if self.path=='/api/messages':
     t=d.get('text')
     if not isinstance(t,str) or not 0<len(t.strip())<=2000:return self.respond({'error':'Enter a message of 1–2,000 characters.'},400)
     cur=c.execute('INSERT INTO messages(role,time,text) VALUES(?,?,?)',(r,dt.datetime.now(dt.timezone.utc).isoformat(),t.strip()))
     queued=mail_ready()
     if queued:
      c.execute('INSERT INTO message_alerts(message_id,recipient,status) VALUES(?,?,?)',(cur.lastrowid,CLIENT if r=='owner' else OWNER,'pending'))
     return self.respond({'ok':True,'email_alert_queued':queued})
    if self.path=='/api/reporting':
     try:
      vals=clean_reporting(d)
      c.execute('''INSERT INTO performance_snapshots
      (period_days,period_end,headway_url,states,services,booked,confirmed,completed,canceled,no_shows,zocdoc_spend_cents,zocdoc_bookings,notes,submitted_role,submitted_utc)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',(*vals,r,dt.datetime.now(dt.timezone.utc).isoformat()))
      return self.respond({'ok':True,'source':'manual aggregate entry','submitted_by':r})
     except (ValueError,TypeError) as e:return self.respond({'error':str(e)},400)
    if self.path!='/api/state':return self.respond({'error':'Not found'},404)
    s=state(c)
    if 'check' in d:
     i,rr,j=d['check'].split('-');i=int(i);j=int(j);assert rr in ('client','owner') and 0<=i<len(W) and 0<=j<len(W[i][3+(rr=='client')]) and type(d['value']) is bool
     if r!='owner' and rr!='client':return self.respond({'error':'Forbidden'},403)
     s['checks'][d['check']]=d['value']
    elif r!='owner':return self.respond({'error':'Forbidden'},403)
    elif 'start' in d:
     if d['start']:dt.date.fromisoformat(d['start'])
     s['start']=d['start']
    elif 'note' in d:
     assert type(d['note']) is int and 0<=d['note']<len(W) and isinstance(d['value'],str) and len(d['value'])<=10000;s['notes'][str(d['note'])]=d['value']
    elif 'blockers' in d:
     assert isinstance(d['blockers'],str) and len(d['blockers'])<=10000;s['blockers']=d['blockers']
    else:return self.respond({'error':'Invalid action'},400)
    c.execute('UPDATE state SET data=? WHERE id=1',(json.dumps(s),));return self.respond({'ok':True})
  except (ValueError,KeyError,TypeError,AssertionError):return self.respond({'error':'Invalid request'},400)
if __name__=='__main__':
 if not all(os.getenv(x) for x in ('OWNER_PASSWORD','CLIENT_PASSWORD')):raise SystemExit('Set OWNER_PASSWORD and CLIENT_PASSWORD before starting.')
 if os.environ['OWNER_PASSWORD']==os.environ['CLIENT_PASSWORD']:raise SystemExit('Use different passwords.')
 if PRODUCTION and not os.getenv('SIGNING_AUDIT_KEY'):
  raise SystemExit('SIGNING_AUDIT_KEY must be configured before production use.')
 db().close();threading.Thread(target=reminders,daemon=True).start();threading.Thread(target=message_alert_worker,daemon=True).start()
 bind='0.0.0.0' if PRODUCTION else '127.0.0.1'
 print(f'Workspace listening on {bind}:{PORT}',flush=True)
 ThreadingHTTPServer((bind,PORT),Handler).serve_forever()
