"""FELTUS Implementation Workspace server.

Runs two ways with the same request handler:
* locally: ``python server.py`` (ThreadingHTTPServer, SQLite, background mail threads)
* on Vercel: the WSGI ``app`` at the bottom of this file (Postgres, Vercel Cron)
"""
import agreement
import dashboard_data
import agreement_archive_v8
import agreement_legacy
import agreement_v7
import mail_transport
import private_documents
import storage
import secrets,http.cookies,os,json,hmac,hashlib,threading,time,datetime as dt,re,decimal,io,email.message
from urllib.parse import parse_qs,urlsplit
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from zoneinfo import ZoneInfo
ROOT=Path(__file__).resolve().parent; W=json.loads((ROOT/'tasks.json').read_text())
OWNER=agreement.EMAIL['owner']; CLIENT=agreement.EMAIL['client'] # the two fixed workspace accounts
ON_VERCEL=bool(os.getenv('VERCEL'))
PRODUCTION = os.getenv('FELTUS_PRODUCTION', '0') == '1' or ON_VERCEL
PORT=int(os.getenv('PORT',os.getenv('FELTUS_PORT','8080')))
DEFAULT={'checks':{},'notes':{},'start':'','blockers':''}; LOCK=threading.RLock(); TZ=ZoneInfo('America/Chicago')
# __Host- cookies are HTTPS-only, host-only (never shared with the public practice website or other subdomains) and Path=/.
COOKIE='__Host-feltus_session' if PRODUCTION else 'feltus_session'
SESSION_TTL=43200
LOGIN_WINDOW=900; MAX_ACCOUNT_FAILURES=10; MAX_IP_FAILURES=30
MAX_BODY=20000; STREAM_CHUNK=1<<20
CHAT_PAGE_SIZE = 40
CHAT_SEARCH_WINDOW = 1000
CHAT_UNREAD_CAP = 100
AGREEMENT_MODULES=(agreement_legacy,agreement_v7,agreement_archive_v8,agreement)
CSP=("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
     "font-src 'self' data:; connect-src 'self'; frame-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'")

def utc_now():return dt.datetime.now(dt.timezone.utc)
def stamp(value):return value.isoformat(timespec='microseconds')
def hashed(value):return hashlib.sha256(('feltus|'+value).encode()).hexdigest()

def db():
 c=storage.connect()
 if not c.postgres: # the Postgres schema is created by storage.ensure_schema()
  c.execute('CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY, data TEXT)'); c.execute('INSERT OR IGNORE INTO state VALUES(1,?)',(json.dumps(DEFAULT),)); c.execute('CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, role TEXT, time TEXT, text TEXT)'); c.execute('CREATE TABLE IF NOT EXISTS sent (date TEXT, recipient TEXT, PRIMARY KEY(date,recipient))')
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
  c.commit()
 return c
def state(c):return json.loads(c.execute('SELECT data FROM state WHERE id=1').fetchone()[0])
def mail_ready():return mail_transport.configured()
def config_problems():
 """Names (never values) of missing or unsafe settings. The app fails closed while any remain."""
 problems=[];owner=os.getenv('OWNER_PASSWORD','');client=os.getenv('CLIENT_PASSWORD','')
 if not owner or not client:problems.append('OWNER_PASSWORD and CLIENT_PASSWORD')
 elif owner==client:problems.append('distinct OWNER_PASSWORD and CLIENT_PASSWORD')
 if PRODUCTION:
  if len(os.getenv('SIGNING_AUDIT_KEY',''))<32:problems.append('SIGNING_AUDIT_KEY (32+ characters)')
  if owner and client and min(len(owner),len(client))<12:problems.append('passwords of 12+ characters')
  if ON_VERCEL and not storage.is_postgres():problems.append('DATABASE_URL')
 return problems
def ensure_agreement():
 """Load the private source agreement into every agreement module (once per instance)."""
 if agreement.SOURCE:return True
 source=private_documents.load('agreement.pdf')
 if not source:return False
 for module in AGREEMENT_MODULES:module._bind(source)
 return True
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

def send_due_reminders(now=None):
 """Email each party their incomplete tasks due today, once per day (after 9 AM Central)."""
 now=now or dt.datetime.now(TZ)
 if now.hour<9 or not mail_ready():return 0
 count=0
 with db() as c:
  for addr,which in ((OWNER,0),(CLIENT,1)):
   c.lock() # re-taken after every commit: serialises duplicate cron invocations
   items=due(state(c),now.date())[which]
   if items and not c.execute('SELECT 1 FROM sent WHERE date=? AND recipient=?',(str(now.date()),addr)).fetchone():
    send(addr,items);c.execute('INSERT INTO sent VALUES(?,?)',(str(now.date()),addr));c.commit();count+=1
 return count
def reminders():
 while True:
  try:send_due_reminders()
  except Exception as e:print('Reminder error:',type(e).__name__,flush=True)
  time.sleep(60)
def process_message_alerts(limit=10):
 """Send generic opposite-party email alerts (never message content). Rows are claimed under a
 database lock so concurrent serverless instances never send the same alert twice."""
 if not mail_ready():return 0
 now=utc_now();stale=stamp(now-dt.timedelta(minutes=5))
 with db() as c:
  c.lock()
  claimed=c.execute("SELECT message_id,recipient,attempts FROM message_alerts WHERE (status='pending' OR (status='sending' AND last_try_utc<?)) AND attempts<3 ORDER BY message_id LIMIT ?",(stale,limit)).fetchall()
  for msg_id,_,_ in claimed:
   c.execute("UPDATE message_alerts SET status='sending',attempts=attempts+1,last_try_utc=? WHERE message_id=?",(stamp(now),msg_id))
 sent=0
 for msg_id,addr,attempts in claimed:
  try:
   mail_transport.send_email(addr,'FELTUS LABS | New project message',
     'A new message is waiting in your FELTUS LABS project workspace.\n\nSign in to view and reply. Do not send clinical or patient information through this workspace.\n\nThis is an automated project notification.')
   result=('sent','Provider accepted message');sent+=1
  except Exception:
   result=('pending' if attempts<2 else 'failed','Provider did not confirm delivery')
  with db() as c:c.execute("UPDATE message_alerts SET status=?,note=? WHERE message_id=?",(*result,msg_id))
 return sent
def message_alert_worker():
 while True:
  try:process_message_alerts()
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

def create_session(role,previous=''):
 """Sessions live in the database so they survive across serverless instances.
 Only a SHA-256 hash of the random token is stored."""
 token=secrets.token_urlsafe(32);now=utc_now()
 with db() as c:
  c.execute('DELETE FROM sessions WHERE expires_utc<=?',(stamp(now),))
  if previous:c.execute('DELETE FROM sessions WHERE token_hash=?',(hashed(previous),))
  c.execute('INSERT INTO sessions(token_hash,role,created_utc,expires_utc) VALUES(?,?,?,?)',(hashed(token),role,stamp(now),stamp(now+dt.timedelta(seconds=SESSION_TTL))))
 return token
def end_session(token):
 if token:
  with db() as c:c.execute('DELETE FROM sessions WHERE token_hash=?',(hashed(token),))
def lookup_session(token):
 if not re.fullmatch(r'[A-Za-z0-9_-]{30,100}',token or ''):return None
 with db() as c:
  row=c.execute('SELECT role FROM sessions WHERE token_hash=? AND expires_utc>?',(hashed(token),stamp(utc_now()))).fetchone()
 return row[0] if row and row[0] in ('owner','client') else None

def chat_cursor(raw, minimum=1):
 if not isinstance(raw,str) or not re.fullmatch(r'[0-9]{1,19}',raw):
  raise ValueError('Invalid message cursor')
 value=int(raw)
 if not minimum<=value<=2**63-1:
  raise ValueError('Invalid message cursor')
 return value

def chat_messages(rows):
 return [{'id':str(mid),'role':role,'time':when,'text':text} for mid,role,when,text in rows]

def chat_history(c,role,query_string):
 values=parse_qs(query_string,keep_blank_values=True,max_num_fields=4)
 if values.keys()-{'before','after','limit','read_after'} or any(len(v)!=1 for v in values.values()):
  raise ValueError('Invalid message options')
 if 'before' in values and 'after' in values:
  raise ValueError('Use one message cursor')
 limit=chat_cursor(values['limit'][0]) if 'limit' in values else (CHAT_PAGE_SIZE if values else 500)
 if values and limit>100:
  raise ValueError('Invalid page size')
 read_after=chat_cursor(values['read_after'][0],0) if 'read_after' in values else None

 criteria=''
 params=[]
 if 'before' in values:
  criteria='WHERE id < ?'
  params.append(chat_cursor(values['before'][0]))
 forward='after' in values
 if forward:
  criteria='WHERE id > ?'
  params.append(chat_cursor(values['after'][0],0))
 order='ASC' if forward else 'DESC'
 rows=c.execute(f'SELECT id,role,time,text FROM messages {criteria} ORDER BY id {order} LIMIT ?',
                (*params,limit+1)).fetchall()
 more=len(rows)>limit
 page=rows[:limit]
 if not forward:
  page.reverse()
 result={'role':role,'email_notifications_available':mail_ready(),'messages':chat_messages(page),
         'next_before':str(page[0][0]) if more and not forward else None,
         'next_after':str(page[-1][0]) if more and forward else None}
 if read_after is not None:
  sender='client' if role=='owner' else 'owner'
  result['unread_count']=c.execute('''SELECT COUNT(*) FROM (
   SELECT id FROM messages WHERE id>? AND role=? ORDER BY id LIMIT ?
  ) AS unread''',(read_after,sender,CHAT_UNREAD_CAP)).fetchone()[0]
 return result

def chat_search(c,data):
 query=data.get('query')
 if not isinstance(query,str) or not 0<len(query.strip())<=120 or '\0' in query:
  raise ValueError('Enter a search of 1–120 characters')
 # Search literal text, including wildcard characters, in bounded slices of the conversation.
 literal=query.strip().replace('!','!!').replace('%','!%').replace('_','!_')
 before=data.get('before')
 criteria='WHERE id < ?' if before is not None else ''
 params=(chat_cursor(before),) if before is not None else ()
 rows=c.execute(f'''WITH scanned AS (
  SELECT id,role,time,text FROM messages {criteria} ORDER BY id DESC LIMIT ?
 ), matches AS (
  SELECT id,role,time,text FROM scanned
  WHERE LOWER(text) LIKE LOWER(?) ESCAPE '!' ORDER BY id DESC LIMIT ?
 )
 SELECT id,role,time,text,NULL AS scanned_count FROM matches
 UNION ALL
 SELECT MIN(id),NULL,NULL,NULL,COUNT(*) FROM scanned''',
 (*params,CHAT_SEARCH_WINDOW,'%'+literal+'%',CHAT_PAGE_SIZE+1)).fetchall()
 oldest_scanned,_,_,_,count=next(row for row in rows if row[4] is not None)
 matches=sorted((row[:4] for row in rows if row[4] is None),reverse=True)
 page=matches[:CHAT_PAGE_SIZE]
 next_before=None
 if len(matches)>CHAT_PAGE_SIZE:
  next_before=str(page[-1][0])
 elif count==CHAT_SEARCH_WINDOW:
  next_before=str(oldest_scanned)
 return {'messages':chat_messages(reversed(page)),'next_before':next_before}

class Handler(BaseHTTPRequestHandler):
 server_version='FELTUS';sys_version=''
 def end_headers(self):
  self.send_header('X-Content-Type-Options','nosniff')
  self.send_header('X-Frame-Options','SAMEORIGIN')
  self.send_header('Referrer-Policy','no-referrer')
  self.send_header('Permissions-Policy','camera=(), microphone=(), geolocation=()')
  self.send_header('X-Robots-Tag','noindex, nofollow, noarchive')
  self.send_header('Cross-Origin-Opener-Policy','same-origin')
  self.send_header('Cross-Origin-Resource-Policy','same-origin')
  if PRODUCTION:self.send_header('Strict-Transport-Security','max-age=31536000; includeSubDomains')
  super().end_headers()
 def client_ip(self):
  if ON_VERCEL: # Vercel overwrites these headers, so clients cannot spoof them
   value=self.headers.get('X-Real-IP') or self.headers.get('X-Forwarded-For','').split(',')[0]
   return value.strip()[:64]
  return self.client_address[0]
 def session_token(self):
  try:
   c=http.cookies.SimpleCookie(self.headers.get('Cookie',''));return c[COOKIE].value
  except (KeyError,http.cookies.CookieError):return ''
 def session_role(self):
  if not hasattr(self,'_role'):self._role=lookup_session(self.session_token())
  return self._role
 def role(self):
  r=self.session_role()
  if not r:self.respond({'error':'Sign in required'},401)
  return r
 def guard(self,check_host=True):
  """Fail closed when misconfigured; optionally serve only the approved host names."""
  problems=config_problems()
  if problems:
   print('Workspace configuration incomplete:',', '.join(problems),flush=True)
   self.respond({'error':'Workspace is not configured.'},503);return True
  hosts={h.strip().lower() for h in os.getenv('FELTUS_ALLOWED_HOSTS','').split(',') if h.strip()}
  if check_host and hosts and self.headers.get('Host','').split(':')[0].lower() not in hosts:
   self.respond({'error':'Not found'},404);return True
  return False
 def cookie_response(self,token,maxage):
  self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Cache-Control','no-store');self.send_header('Set-Cookie',f'{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={maxage}' + ('; Secure' if PRODUCTION else ''));self.end_headers();self.wfile.write(b'{"ok":true}')
 def page(self,name):
  self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.send_header('Cache-Control','no-store');self.send_header('Content-Security-Policy',CSP);self.end_headers();self.wfile.write((ROOT/name).read_bytes())
 def redirect(self,target):
  self.send_response(302);self.send_header('Location',target);self.send_header('Cache-Control','no-store');self.end_headers()
 def respond(self,obj,status=200):
  b=json.dumps(obj).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(b)
 def write_body(self,data):
  """Write a (possibly large) body in chunks; the WSGI adapter streams these to the client."""
  for i in range(0,len(data),STREAM_CHUNK):self.wfile.write(data[i:i+STREAM_CHUNK])
 def binary(self,b,name,download=False):
  self.send_response(200);self.send_header("Content-Type","application/pdf");self.send_header("Content-Length",str(len(b)));self.send_header("Content-Disposition",("attachment" if download else "inline")+'; filename="'+name+'"');self.send_header("Cache-Control","private, no-store");self.end_headers();self.write_body(b)
 def cron(self):
  """Vercel Cron (daily): due-task reminders, alert retries and session cleanup."""
  secret=os.getenv('CRON_SECRET','')
  supplied=self.headers.get('Authorization','')
  if len(secret)<16 or not hmac.compare_digest(supplied.encode(),('Bearer '+secret).encode()):return self.respond({'error':'Not found'},404)
  result={'ok':True,'reminders':0,'alerts':0}
  try:result['reminders']=send_due_reminders()
  except Exception as e:print('Reminder error:',type(e).__name__,flush=True);result['ok']=False
  try:result['alerts']=process_message_alerts()
  except Exception as e:print('Message alert error:',type(e).__name__,flush=True);result['ok']=False
  with db() as c:
   c.execute('DELETE FROM sessions WHERE expires_utc<=?',(stamp(utc_now()),))
   c.execute('DELETE FROM login_failures WHERE at_utc<=?',(stamp(utc_now()-dt.timedelta(days=1)),))
  return self.respond(result)
 def do_GET(self):
  self.path,_,query_string=self.path.partition("?")
  # Vercel Cron may call the deployment's own host name; the route is protected by CRON_SECRET instead.
  if self.guard(check_host=self.path!='/api/cron/daily'):return
  if self.path=='/robots.txt':
   body=b'User-agent: *\nDisallow: /\n'
   self.send_response(200);self.send_header('Content-Type','text/plain; charset=utf-8');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body);return
  if self.path=='/api/cron/daily':return self.cron()
  if self.path in ("/mobile.css","/mobile.js","/workspace-chat.css","/workspace-chat.js"):
   if self.path.startswith('/workspace-chat.') and not self.role():return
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
   return self.redirect("/dashboard") if self.session_role() else self.page("login.html")
  if self.path=="/dashboard":
   return self.page("dashboard.html") if self.session_role() else self.redirect("/")
  if self.path in ("/workspace","/index.html"):
   return self.page("index.html") if self.session_role() else self.redirect("/")
  r=self.role()
  if not r:return
  if self.path.startswith('/api/agreement') or self.path.startswith('/documents/agreement') or self.path in ('/documents/signed.pdf','/documents/prior-v8.pdf','/documents/prior-v7.pdf','/documents/legacy-agreement.pdf'):
   if not ensure_agreement():return self.respond({'error':'Private agreement document is not installed. Contact FELTUS LABS.'},503)
  if self.path in ('/documents/mockups.pdf','/documents/mockups-download.pdf','/documents/owner-mockups.pdf','/documents/client-mockups.pdf','/documents/client-mockups-download.pdf','/documents/owner-mockups-download.pdf'):
   owner_view=self.path.startswith('/documents/owner-') or (self.path.startswith('/documents/mockups') and r=='owner')
   if owner_view and r!='owner':return self.respond({'error':'Owner access required'},403)
   file=private_documents.load('mockups.pdf' if owner_view else 'client-mockups.pdf')
   if not file:return self.respond({'error':'Private mockup PDF not installed.'},503)
   return self.binary(file,'FELTUS-Owner-Mockups.pdf' if owner_view else 'FELTUS-Client-Mockups.pdf',self.path.endswith('download.pdf'))
  with db() as c:
   if self.path=='/api/agreement':return self.respond(agreement.status(c,r))
   if self.path in ('/documents/agreement.pdf','/documents/agreement-download.pdf','/documents/signed.pdf'):
    try:return self.binary(agreement.pdf(c,self.path.endswith('signed.pdf')), 'FELTUS-Signed-Agreement.pdf' if self.path.endswith('signed.pdf') else 'FELTUS-Agreement.pdf',self.path.endswith(('signed.pdf','download.pdf')))
    except ValueError as e:return self.respond({'error':str(e)},409)
   if self.path=='/documents/prior-v8.pdf':
    try:
     archived=agreement_archive_v8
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
   if self.path=='/api/dashboard':return self.respond(dashboard_data.summary(c,r,W,mail_ready()))
   if self.path=='/api/state':return self.respond({'role':r,'state':state(c),'mail':mail_ready()})
   if self.path=='/api/messages':
    try:return self.respond(chat_history(c,r,query_string))
    except ValueError:return self.respond({'error':'Invalid message page'},400)
   if self.path=='/api/reporting':
    rows=c.execute('''SELECT id,period_days,period_end,headway_url,states,services,booked,confirmed,completed,canceled,no_shows,zocdoc_spend_cents,zocdoc_bookings,notes,submitted_role,submitted_utc FROM performance_snapshots ORDER BY id DESC LIMIT 24''').fetchall()
    keys=('id','period_days','period_end','headway_url','states','services','booked','confirmed','completed','canceled','no_shows','zocdoc_spend_cents','zocdoc_bookings','notes','submitted_role','submitted_utc')
    return self.respond({'role':r,'reports':[dict(zip(keys,row)) for row in rows]})
  self.respond({'error':'Not found'},404)
 def login(self):
  try:
   if self.headers.get('Content-Type','').split(';')[0]!='application/json':return self.respond({'error':'JSON required'},415)
   n=int(self.headers.get('Content-Length',0));assert 0<n<=4096;d=json.loads(self.rfile.read(n));u=d['email'].strip().lower();p=d['password'];assert isinstance(p,str)
  except (ValueError,KeyError,TypeError,AttributeError,AssertionError):return self.respond({'error':'Invalid request'},400)
  # Database-backed throttling works across serverless instances (in-memory counters would not).
  account_key=hashed('email|'+u[:320]);ip_key=hashed('ip|'+self.client_ip());since=stamp(utc_now()-dt.timedelta(seconds=LOGIN_WINDOW))
  with db() as c:
   account=c.execute('SELECT COUNT(*) FROM login_failures WHERE email_hash=? AND at_utc>?',(account_key,since)).fetchone()[0]
   network=c.execute('SELECT COUNT(*) FROM login_failures WHERE ip_hash=? AND at_utc>?',(ip_key,since)).fetchone()[0]
  if account>=MAX_ACCOUNT_FAILURES or network>=MAX_IP_FAILURES:
   time.sleep(.4);return self.respond({'error':'Too many sign-in attempts. Wait 15 minutes and try again.'},429)
  for role,addr in [('owner',OWNER),('client',CLIENT)]:
   pw=os.getenv(role.upper()+'_PASSWORD','')
   if pw and hmac.compare_digest(u.encode(),addr.encode()) and hmac.compare_digest(p.encode(),pw.encode()):
    with db() as c:c.execute('DELETE FROM login_failures WHERE email_hash=?',(account_key,))
    return self.cookie_response(create_session(role,self.session_token()),SESSION_TTL)
  with db() as c:c.execute('INSERT INTO login_failures(email_hash,ip_hash,at_utc) VALUES(?,?,?)',(account_key,ip_key,stamp(utc_now())))
  time.sleep(.4);return self.respond({'error':'Invalid credentials'},401)
 def do_POST(self):
  if self.guard():return
  allowed={f'http://127.0.0.1:{PORT}',f'http://localhost:{PORT}'}
  if PRODUCTION:
   allowed={f'https://{self.headers.get("Host","")}'}
   configured=os.getenv('FELTUS_PUBLIC_ORIGIN','').rstrip('/')
   if configured:allowed.add(configured)
  if self.headers.get('Origin') not in allowed and not (not PRODUCTION and self.headers.get('Origin') is None):return self.respond({'error':'Forbidden origin'},403)
  if self.path=='/api/login':return self.login()
  if self.path=='/api/logout':
   end_session(self.session_token())
   return self.cookie_response('',0)
  r=self.role()
  if not r:return
  if self.headers.get('Content-Type','').split(';')[0]!='application/json':return self.respond({'error':'JSON required'},415)
  alert=None
  try:
   n=int(self.headers.get('Content-Length',0));assert 0<n<=MAX_BODY;d=json.loads(self.rfile.read(n));assert isinstance(d,dict)
   if self.path=='/api/messages/search':
    with db() as c:return self.respond(chat_search(c,d))
   if self.path.startswith('/api/agreement/') and not ensure_agreement():return self.respond({'error':'Private agreement document is not installed.'},503)
   with LOCK,db() as c:
    c.lock() # one writer at a time across all instances (shared state JSON, audit hash chain)
    if self.path in ('/api/agreement/prepare','/api/agreement/reviewed','/api/agreement/request-code','/api/agreement/sign','/api/agreement/resend-signed'):
     meta={'remote_addr':self.client_ip(),'user_agent':self.headers.get('User-Agent','')[:250]}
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
       c.lock() # the commit above released the transaction lock; email_signed extends the audit chain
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
     msg_id=c.insert_returning_id('INSERT INTO messages(role,time,text) VALUES(?,?,?)',(r,dt.datetime.now(dt.timezone.utc).isoformat(),t.strip()))
     queued=mail_ready()
     if queued:
      c.execute('INSERT INTO message_alerts(message_id,recipient,status) VALUES(?,?,?)',(msg_id,CLIENT if r=='owner' else OWNER,'pending'))
     alert={'ok':True,'email_alert_queued':queued}
    elif self.path=='/api/reporting':
     try:
      vals=clean_reporting(d)
      c.execute('''INSERT INTO performance_snapshots
      (period_days,period_end,headway_url,states,services,booked,confirmed,completed,canceled,no_shows,zocdoc_spend_cents,zocdoc_bookings,notes,submitted_role,submitted_utc)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',(*vals,r,dt.datetime.now(dt.timezone.utc).isoformat()))
      return self.respond({'ok':True,'source':'manual aggregate entry','submitted_by':r})
     except (ValueError,TypeError) as e:return self.respond({'error':str(e)},400)
    elif self.path!='/api/state':return self.respond({'error':'Not found'},404)
    else:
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
  # The message is committed; send the opposite-party email alert now (serverless has no background thread).
  if alert['email_alert_queued']:
   try:process_message_alerts(limit=3)
   except Exception as e:print('Message alert error:',type(e).__name__,flush=True)
  return self.respond(alert)

class WSGIHandler(Handler):
 """Runs the same Handler for one WSGI request (Vercel Python runtime)."""
 def __init__(self,environ):
  try:declared=int(environ.get('CONTENT_LENGTH') or 0)
  except ValueError:declared=0
  body=environ['wsgi.input'].read(min(declared,MAX_BODY+1)) if declared>0 else b''
  self.rfile=io.BytesIO(body);self.wfile=io.BytesIO();self._stream=None
  self.command=environ.get('REQUEST_METHOD','GET').upper()
  query=environ.get('QUERY_STRING','')
  self.path=(environ.get('PATH_INFO') or '/')+('?'+query if query else '')
  self.request_version='HTTP/1.1';self.requestline=f'{self.command} {self.path} HTTP/1.1'
  self.client_address=(environ.get('REMOTE_ADDR',''),0);self.close_connection=True;self.server=None
  headers=email.message.Message()
  for key,value in environ.items():
   if key.startswith('HTTP_'):headers[key[5:].replace('_','-').title()]=value
  if environ.get('CONTENT_TYPE'):headers['Content-Type']=environ['CONTENT_TYPE']
  if declared:headers['Content-Length']=str(declared)
  self.headers=headers
 def log_message(self,format,*args):pass # keep IPs and paths out of shared platform logs
 def write_body(self,data):self._stream=data
 def run(self,start_response):
  if self.command not in ('GET','POST'):
   start_response('405 Method Not Allowed',[('Allow','GET, POST'),('Content-Type','application/json'),('Cache-Control','no-store'),('X-Content-Type-Options','nosniff')])
   return [b'{"error":"Method not allowed"}']
  try:
   getattr(self,'do_'+self.command)()
  except Exception as e:
   print('Unhandled request error:',type(e).__name__,flush=True)
   start_response('500 Internal Server Error',[('Content-Type','application/json'),('Cache-Control','no-store'),('X-Content-Type-Options','nosniff')])
   return [b'{"error":"Server error"}']
  head,_,body=self.wfile.getvalue().partition(b'\r\n\r\n')
  lines=head.decode('latin-1').split('\r\n')
  headers=[tuple(line.split(': ',1)) for line in lines[1:] if line]
  start_response(lines[0].split(' ',1)[1],[h for h in headers if h[0].lower() not in ('server','date')])
  if self._stream is None:return [body]
  data=self._stream # streamed in 1 MiB chunks: large mockup PDFs exceed the 4.5 MB buffered limit
  return (data[i:i+STREAM_CHUNK] for i in range(0,len(data),STREAM_CHUNK))

def app(environ,start_response):
 """WSGI entrypoint used by Vercel (see pyproject.toml [tool.vercel])."""
 return WSGIHandler(environ).run(start_response)

if __name__=='__main__':
 if not all(os.getenv(x) for x in ('OWNER_PASSWORD','CLIENT_PASSWORD')):raise SystemExit('Set OWNER_PASSWORD and CLIENT_PASSWORD before starting.')
 if os.environ['OWNER_PASSWORD']==os.environ['CLIENT_PASSWORD']:raise SystemExit('Use different passwords.')
 if PRODUCTION and not os.getenv('SIGNING_AUDIT_KEY'):
  raise SystemExit('SIGNING_AUDIT_KEY must be configured before production use.')
 db().close();threading.Thread(target=reminders,daemon=True).start();threading.Thread(target=message_alert_worker,daemon=True).start()
 bind='0.0.0.0' if PRODUCTION else '127.0.0.1'
 print(f'Workspace listening on {bind}:{PORT}',flush=True)
 ThreadingHTTPServer((bind,PORT),Handler).serve_forever()
