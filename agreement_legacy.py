import datetime as dt, hashlib, hmac, os, json, fitz
from pathlib import Path
ROOT=Path(__file__).resolve().parent
SOURCE=(Path(os.getenv('FELTUS_DOCUMENTS_DIR', str(ROOT/'documents')))/'agreement.pdf').read_bytes() if (Path(os.getenv('FELTUS_DOCUMENTS_DIR', str(ROOT/'documents')))/'agreement.pdf').is_file() else b''
VERSION=hashlib.sha256(SOURCE).hexdigest()
CONSENT='I have reviewed this agreement including Exhibit A, consent to electronic records and signatures, and intend my typed name to be my signature.'
NAMES={'owner':'Kym Feltus','client':'Micah Craig'}
def init(c):
 c.execute('CREATE TABLE IF NOT EXISTS agreement_v6 (version TEXT PRIMARY KEY, effective TEXT NOT NULL, address TEXT NOT NULL, pdf BLOB NOT NULL)')
 c.execute('CREATE TABLE IF NOT EXISTS executed_v6 (version TEXT PRIMARY KEY, pdf BLOB NOT NULL)')
 c.execute('CREATE TABLE IF NOT EXISTS signatures_v6 (version TEXT, role TEXT, name TEXT, signed TEXT, consent TEXT, digest TEXT, PRIMARY KEY(version,role))')
def record(c):
 init(c); row=c.execute('SELECT effective,address,pdf FROM agreement_v6 WHERE version=?',(VERSION,)).fetchone(); sigs=[dict(zip(('role','name','signed','consent','digest'),x)) for x in c.execute('SELECT role,name,signed,consent,digest FROM signatures_v6 WHERE version=? ORDER BY signed',(VERSION,))]; return row,sigs
def info(c,r):
 row,sigs=record(c);return {'role':r,'prepared':bool(row),'effective':row[0] if row else '', 'address':row[1] if row else '', 'digest':hashlib.sha256(row[2]).hexdigest() if row else '', 'signatures':sigs,'name':NAMES[r],'consent':CONSENT}
def replace(page,old,new):
 rect=page.search_for(old)[0]; page.add_redact_annot(rect,fill=(1,1,1));page.apply_redactions(images=0,graphics=0); result=page.insert_textbox(fitz.Rect(rect.x0,rect.y0,558,rect.y1+3),new,fontsize=10,fontname='helv',color=(.13,.12,.21));
 if result<0:raise ValueError('Text too long')
def prepare(c,r,d):
 if r!='owner':raise PermissionError()
 row,sigs=record(c)
 if row or sigs:raise ValueError('Agreement already prepared; revision requires a new agreement version.')
 effective=dt.date.fromisoformat(d['effective']).isoformat(); address=d['address'].strip();
 if not 3<=len(address)<=80 or any(ord(x)<32 or ord(x)>126 for x in address):raise ValueError('Enter a single-line address (3–80 characters).')
 p=fitz.open(stream=SOURCE,filetype='pdf');replace(p[0],'Effective date: ____________________ (the "Effective Date")',f'Effective date: {effective} (the "Effective Date")');replace(p[0],'Principal business address: __________________________________________ ("Client")',f'Principal business address: {address} ("Client")'); b=p.tobytes(garbage=4,deflate=True);p.close();c.execute('INSERT INTO agreement_v6 VALUES(?,?,?,?)',(VERSION,effective,address,b));return info(c,r)
def sign(c,r,d):
 row,sigs=record(c)
 if not row:raise ValueError('Prepare agreement first')
 digest=hashlib.sha256(row[2]).hexdigest()
 if d.get('digest')!=digest or d.get('consent') is not True or d.get('name','').strip()!=NAMES[r]:raise ValueError('Review the current agreement, type your name exactly, and consent.')
 pw=os.getenv(r.upper()+'_PASSWORD',''); supplied=d.get('password','')
 if not isinstance(supplied,str) or not pw or not hmac.compare_digest(pw.encode(),supplied.encode()):raise PermissionError('Password verification failed')
 if any(s['role']==r for s in sigs):raise ValueError('Already signed')
 c.execute('INSERT INTO signatures_v6 VALUES(?,?,?,?,?,?)',(VERSION,r,NAMES[r],dt.datetime.now(dt.timezone.utc).isoformat(),CONSENT,digest))
 if len(sigs)==1:c.execute('INSERT INTO executed_v6 VALUES(?,?)',(VERSION,pdf(c,True)))
 return info(c,r)
def pdf(c,executed=False):
 row,sigs=record(c); b=row[2] if row else SOURCE
 if not executed:return b
 if len(sigs)!=2:raise ValueError('Both signatures are required')
 saved=c.execute('SELECT pdf FROM executed_v6 WHERE version=?',(VERSION,)).fetchone()
 if saved:return saved[0]
 p=fitz.open(stream=b,filetype='pdf'); page=p[5]
 for s in sigs:
  y=267.7 if s['role']=='owner' else 369.9
  page.draw_rect(fitz.Rect(101,y-11,338,y+3),color=None,fill=(1,1,1),overlay=True);page.insert_text((105,y),s['name'],fontname='hebi',fontsize=12,color=(.28,.12,.55));
  page.draw_rect(fitz.Rect(80,y+34,338,y+49),color=None,fill=(1,1,1),overlay=True);page.insert_text((84,y+45),s['signed'][:10]+' UTC',fontsize=10)
 page=p.new_page(width=612,height=792);page.insert_text((54,60),'Electronic signature record',fontsize=22,fontname='hebo');page.insert_text((54,90),'FELTUS LABS / M.R.-Gen-C Psychiatry',fontsize=12);page.insert_text((54,120),'Reviewed document SHA-256:',fontsize=11);page.insert_text((54,137),sigs[0]['digest'],fontsize=9,fontname='cour');
 for i,s in enumerate(sigs):
  y=175+i*140;page.insert_text((54,y),s['role'].upper()+' | '+s['name'],fontsize=14,fontname='hebo');page.insert_text((54,y+23),s['signed'],fontsize=10);page.insert_textbox(fitz.Rect(54,y+35,558,y+90),s['consent'],fontsize=11);page.insert_text((54,y+105),'Authenticated account; password re-confirmed.',fontsize=10)
 page.insert_textbox(fitz.Rect(54,500,558,580),'Typed electronic signatures, not certificate-based digital signatures. This record identifies the exact prepared agreement reviewed by both parties.',fontsize=11);out=p.tobytes(garbage=4,deflate=True);p.close();return out
