import datetime as dt, hashlib, hmac, os, fitz
from pathlib import Path
from zoneinfo import ZoneInfo
import agreement_legacy as legacy
ROOT=Path(__file__).resolve().parent
SOURCE=(Path(os.getenv('FELTUS_DOCUMENTS_DIR', str(ROOT/'documents')))/'agreement.pdf').read_bytes() if (Path(os.getenv('FELTUS_DOCUMENTS_DIR', str(ROOT/'documents')))/'agreement.pdf').is_file() else b''
VERSION=hashlib.sha256(SOURCE+b'|v7-client-signature-effective-date').hexdigest()
TZ=ZoneInfo('America/Chicago')
NAMES={'owner':'Kym Feltus','client':'Micah Craig'}
CONSENT='I reviewed the complete agreement including Exhibit A, consent to electronic records and signatures, and intend my typed name to be my signature. The effective date is the Central Time calendar date of the client signature; the provider signs afterward.'
EFFECTIVE='Effective date: ____________________ (the "Effective Date")'
ADDRESS='Principal business address: __________________________________________ ("Client")'
SIGN='Signature: __________________________________________'
DATE='Date: ______________________________________________'
def init(c):
 c.execute('CREATE TABLE IF NOT EXISTS agreement_v7 (version TEXT PRIMARY KEY, address TEXT NOT NULL, pdf BLOB NOT NULL)')
 c.execute('CREATE TABLE IF NOT EXISTS signatures_v7 (version TEXT, role TEXT, name TEXT, signed TEXT, consent TEXT, digest TEXT, PRIMARY KEY(version,role))')
 c.execute('CREATE TABLE IF NOT EXISTS executed_v7 (version TEXT PRIMARY KEY, pdf BLOB NOT NULL)')
def record(c):
 init(c); row=c.execute('SELECT address,pdf FROM agreement_v7 WHERE version=?',(VERSION,)).fetchone(); sigs=[dict(zip(('role','name','signed','consent','digest'),x)) for x in c.execute('SELECT role,name,signed,consent,digest FROM signatures_v7 WHERE version=? ORDER BY signed',(VERSION,))];return row,sigs
def old_signed(c):
 _,sigs=legacy.record(c);return len(sigs)
def local(s):return dt.datetime.fromisoformat(s).astimezone(TZ)
def stamp(s):return local(s).strftime('%Y-%m-%d %I:%M:%S %p %Z')
def effective(sigs):
 s=next((s for s in sigs if s['role']=='client'),None);return local(s['signed']).date().isoformat() if s else ''
def hashbytes(b):return hashlib.sha256(b).hexdigest()
def replace(page,rect,new,size=10):
 rect=fitz.Rect(rect);page.add_redact_annot(rect,fill=(1,1,1));page.apply_redactions(images=0,graphics=0)
 if page.insert_textbox(fitz.Rect(rect.x0,rect.y0,558,rect.y1+3),new,fontsize=size,fontname='helv',color=(.13,.12,.21))<0:raise ValueError('Text does not fit the agreement')
def reviewed(row):return row[1] if row else SOURCE
def with_signatures(row,sigs,audit=False):
 p=fitz.open(stream=reviewed(row),filetype='pdf'); eff=effective(sigs)
 if eff:replace(p[0],p[0].search_for(EFFECTIVE)[0],f'Effective date: {eff} (the "Effective Date") | Client signed: {stamp(next(s for s in sigs if s["role"]=="client")["signed"])}',9)
 page=p[5]; sr=page.search_for(SIGN); dr=page.search_for(DATE)
 for s in sigs:
  i=0 if s['role']=='owner' else 1
  replace(page,sr[i],'Signature: '+s['name']+' (electronically signed)');replace(page,dr[i],'Date: '+stamp(s['signed']))
 if audit:
  page=p.new_page(width=612,height=792);page.insert_text((54,60),'Electronic signature record',fontsize=22,fontname='hebo');page.insert_text((54,90),'FELTUS LABS / M.R.-Gen-C Psychiatry',fontsize=12);page.insert_text((54,115),'Effective date (client signature, Central Time): '+eff,fontsize=11)
  for i,s in enumerate(sigs):
   y=150+i*210;page.insert_text((54,y),s['role'].upper()+' | '+s['name'],fontsize=14,fontname='hebo');page.insert_text((54,y+23),stamp(s['signed'])+' | '+s['signed'],fontsize=9);page.insert_text((54,y+43),'Reviewed PDF SHA-256:',fontsize=10);page.insert_text((54,y+59),s['digest'],fontsize=9,fontname='cour');page.insert_textbox(fitz.Rect(54,y+72,558,y+155),s['consent'],fontsize=11);page.insert_text((54,y+170),'Authenticated account; password re-confirmed.',fontsize=10)
  page.insert_textbox(fitz.Rect(54,590,558,680),'The client reviewed the address-completed agreement with the effective date pending. The provider reviewed that agreement with the client signature and effective date applied. Typed electronic signatures are not certificate-based digital signatures.',fontsize=11)
 out=p.tobytes(garbage=4,deflate=True);p.close();return out
def review_pdf(c,row,sigs):
 # Stable exact bytes for owner review, even across calls: persisted on client signing.
 if sigs:
  return c.execute('SELECT pdf FROM agreement_v7 WHERE version=?',(VERSION,)).fetchone()[0]
 return reviewed(row)
def info(c,r):
 row,sigs=record(c);return {'role':r,'prepared':bool(row),'effective':effective(sigs),'address':row[0] if row else '', 'digest':hashbytes(review_pdf(c,row,sigs)) if row else '', 'signatures':sigs,'name':NAMES[r],'consent':CONSENT,'legacy_signatures':old_signed(c)}
def prepare(c,r,d):
 if r!='client':raise PermissionError('Only the client may enter their business address.')
 row,sigs=record(c)
 if old_signed(c):raise ValueError('A prior signed version exists. Review it before replacing the agreement.')
 if row or sigs:raise ValueError('Agreement details already locked.')
 address=d['address'].strip()
 if not 3<=len(address)<=75 or any(ord(x)<32 or ord(x)>126 for x in address):raise ValueError('Enter a single-line business address (3–75 characters).')
 p=fitz.open(stream=SOURCE,filetype='pdf');replace(p[0],p[0].search_for(ADDRESS)[0],f'Principal business address: {address} ("Client")',9);b=p.tobytes(garbage=4,deflate=True);p.close();c.execute('INSERT INTO agreement_v7 VALUES(?,?,?)',(VERSION,address,b));return info(c,r)
def sign(c,r,d):
 row,sigs=record(c)
 if old_signed(c):raise ValueError('A prior signed version exists; new signing is blocked.')
 if not row:raise ValueError('Client must provide business address first.')
 if any(s['role']==r for s in sigs):raise ValueError('Already signed')
 if r=='owner' and not effective(sigs):raise ValueError('Awaiting client signature.')
 digest=hashbytes(review_pdf(c,row,sigs))
 if d.get('digest')!=digest or d.get('consent') is not True or d.get('name','').strip()!=NAMES[r]:raise ValueError('Review the current agreement, confirm your name and consent.')
 pw=os.getenv(r.upper()+'_PASSWORD','');supplied=d.get('password','')
 if not isinstance(supplied,str) or not pw or not hmac.compare_digest(pw.encode(),supplied.encode()):raise PermissionError('Password verification failed')
 signed=dt.datetime.now(dt.timezone.utc).isoformat();c.execute('INSERT INTO signatures_v7 VALUES(?,?,?,?,?,?)',(VERSION,r,NAMES[r],signed,CONSENT,digest));_,new=record(c)
 if r=='client':
  b=with_signatures(row,new);c.execute('UPDATE agreement_v7 SET pdf=? WHERE version=?',(b,VERSION))
 else:
  # Client signature and date are already present in the persisted review PDF.
  p=fitz.open(stream=row[1],filetype='pdf');page=p[5];s=new[-1];replace(page,page.search_for(SIGN)[0],'Signature: '+s['name']+' (electronically signed)');replace(page,page.search_for(DATE)[0],'Date: '+stamp(s['signed']));
  a=p.new_page(width=612,height=792);a.insert_text((54,60),'Electronic signature record',fontsize=22,fontname='hebo');a.insert_text((54,90),'Effective date (Central Time): '+effective(new),fontsize=12)
  for i,s in enumerate(new):
   y=130+i*205;a.insert_text((54,y),s['role'].upper()+' | '+s['name'],fontsize=14,fontname='hebo');a.insert_text((54,y+23),stamp(s['signed'])+' | '+s['signed'],fontsize=9);a.insert_text((54,y+43),'Reviewed PDF SHA-256:',fontsize=10);a.insert_text((54,y+59),s['digest'],fontsize=9,fontname='cour');a.insert_textbox(fitz.Rect(54,y+72,558,y+155),s['consent'],fontsize=11);a.insert_text((54,y+170),'Authenticated account; password re-confirmed.',fontsize=10)
  a.insert_textbox(fitz.Rect(54,570,558,650),'The client reviewed the agreement with the effective date pending. The provider reviewed the agreement with the client signature and effective date applied. Typed electronic signatures are not certificate-based digital signatures.',fontsize=11);b=p.tobytes(garbage=4,deflate=True);p.close();c.execute('INSERT INTO executed_v7 VALUES(?,?)',(VERSION,b))
 return info(c,r)
def pdf(c,executed=False):
 row,sigs=record(c)
 saved=c.execute('SELECT pdf FROM executed_v7 WHERE version=?',(VERSION,)).fetchone()
 if saved:return saved[0]
 if executed:raise ValueError('Both signatures are required')
 return reviewed(row)
