const ICONS={"workspace": "<path d=\"M3 10.5 12 3l9 7.5V21H3z\"/><path d=\"M9 21v-7h6v7\"/>", "agreement": "<path d=\"M6 3h9l4 4v14H6z\"/><path d=\"M15 3v5h5M9 12h7M9 16h7\"/>", "mockups": "<rect x=\"4\" y=\"2\" width=\"16\" height=\"20\" rx=\"3\"/><path d=\"M9 18h6M8 6h8v8H8z\"/>", "reporting": "<path d=\"M4 20V4M4 20h17M8 16v-4M13 16V8M18 16V5\"/>", "chat": "<path d=\"M20 12a8 8 0 0 1-8 8 9 9 0 0 1-4-.9L3 21l1.9-5A8 8 0 1 1 20 12Z\"/><path d=\"M8 12h8\"/>"};
const NAV=[["workspace", "/workspace", "Project"], ["agreement", "/agreement", "Contract"], ["mockups", "/mockups", "Previews"], ["reporting", "/reporting", "Reports"], ["chat", "/workspace#messages-section", "Chat"]];
(()=>{
 if(document.body.classList.contains('page-login'))return;
 const path=location.pathname;
 const page=document.body.dataset.page||'workspace';
 const icon=(name)=>{const paths=ICONS[name];return `<svg aria-hidden="true" viewBox="0 0 24 24">${paths}</svg>`};
 const top=document.createElement('div');top.className='mobile-topbar';top.innerHTML='<a href="/workspace" class="mobile-logo"><span class="mobile-monogram">F</span><span><span class="mobile-logo-text">FELTUS LABS</span><span class="mobile-logo-sub">Marketing implementation</span></span></a><div class="mobile-topright"><span class="mobile-role" id="mobile-role">PRIVATE</span><button class="mobile-more" type="button" aria-label="Open account menu" aria-expanded="false">⋯</button></div>';
 const menu=document.createElement('nav');menu.className='mobile-menu';menu.setAttribute('aria-label','More options');menu.hidden=true;menu.innerHTML='<a href="/workspace">Implementation checklist</a><a href="/agreement">Agreement and signatures</a><a href="/mockups">Product preview gallery</a><a href="/reporting">Aggregate reporting</a><button type="button" id="mobile-signout">Sign out securely</button>';
 const tab=document.createElement('nav');tab.className='mobile-tabbar';tab.setAttribute('aria-label','Mobile navigation');
 tab.innerHTML=NAV.map(([key,url,label])=>`<a class="mobile-tab ${key===page?'active':''}" href="${url}" ${key===page?'aria-current="page"':''}>${icon(key)}<span>${label}</span></a>`).join('');
 document.body.prepend(top,menu);
 document.body.append(tab);
 const more=top.querySelector('.mobile-more');more.addEventListener('click',()=>{menu.hidden=!menu.hidden;more.setAttribute('aria-expanded',String(!menu.hidden));});
 document.addEventListener('keydown',(e)=>{if(e.key==='Escape'){menu.hidden=true;more.setAttribute('aria-expanded','false')}});
 document.addEventListener('click',e=>{if(!top.contains(e.target)&&!menu.contains(e.target)){menu.hidden=true;more.setAttribute('aria-expanded','false')}});
 menu.querySelector('#mobile-signout').addEventListener('click',async()=>{try{const r=await fetch('/api/logout',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});if(r.ok)location.replace('/');else alert('Unable to sign out. Try again.')}catch(e){alert('Server unavailable.')} });
 fetch('/api/state',{cache:'no-store'}).then(r=>r.ok?r.json():null).then(d=>{if(d){const badge=top.querySelector('#mobile-role');badge.textContent=d.role==='owner'?'OWNER':'CLIENT';document.body.dataset.role=d.role;if(d.role==='client'){let reset=document.querySelector('#reset');if(reset)reset.hidden=true;}}}).catch(()=>{});
 if(page==='workspace'){
  const box=document.querySelector('.shell');
  if(box){let welcome=document.createElement('section');welcome.className='mobile-welcome';welcome.innerHTML='<div class="mw-eyebrow">M.R.-Gen-C Psychiatry · Project workspace</div><h1>Your launch.<br><span>In motion.</span></h1><p>Track what matters, review each step, and keep the implementation moving.</p><div class="mw-status" id="mobile-progress">30-day implementation · Progress loading</div>';box.prepend(welcome);
   let overall=document.getElementById('overall');if(overall){const update=()=>{let value=overall.textContent.trim();document.getElementById('mobile-progress').textContent=value?'30-day implementation · '+value+' complete':'30-day implementation · Ready to begin';};new MutationObserver(update).observe(overall,{childList:true,subtree:true,characterData:true});update();}}
  const chat=document.querySelector('.comm');if(chat)chat.id='messages-section';
  // Make the message thread feel like an actual conversation, not a generic comment list.
  // The existing app still escapes and supplies message content.
  if(location.hash==='#messages-section'){setTimeout(()=>{document.getElementById('messages-section')?.scrollIntoView({block:'start',behavior:'smooth'});},550);}
  tab.querySelector('a[href$="#messages-section"]').addEventListener('click',e=>{if(location.pathname==='/workspace'){e.preventDefault();document.getElementById('messages-section')?.scrollIntoView({behavior:'smooth',block:'start'});history.replaceState(null,'','#messages-section');tab.querySelectorAll('.mobile-tab').forEach(a=>{a.classList.toggle('active',a.getAttribute('href').endsWith('#messages-section'));});}});
 }
 if(page==='agreement'){
  let frame=document.getElementById('pdf-frame');
  if(frame){const hint=document.createElement('div');hint.className='mobile-pdf-tip';hint.innerHTML='<strong>Reading on your phone?</strong> Open the full PDF in your document viewer using the button above. Review all pages and Exhibit A before confirming.';frame.after(hint);}
 }
})();