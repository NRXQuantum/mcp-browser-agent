"""In-page scripts shared by the snapshot tool, compact queries and stale-ref recovery."""

# Scans the same set of interactive elements for all three callers, so a ref handed out by
# snapshot() can be found again by role/name or by its stored signature.
SNAPSHOT_JS = """(max) => {
 const sel='a[href],button,input,select,textarea,summary,[role=button],[role=link],[role=checkbox],[role=tab],[role=menuitem],[role=textbox],[role=combobox],[onclick],[contenteditable=""],[contenteditable=true]';
 const root=document.documentElement; let n=parseInt(root.dataset.mbaN||'0'); const out=[];
 for (const el of document.querySelectorAll(sel)) {
  const r=el.getBoundingClientRect(), cs=getComputedStyle(el);
  if (r.width<2||r.height<2||cs.visibility==='hidden'||cs.display==='none') continue;
  let ref=el.getAttribute('data-mba-ref'); if(!ref){ref=String(++n); el.setAttribute('data-mba-ref',ref);}
  const t=(el.type||'').toLowerCase(), ac=(el.autocomplete||'').toLowerCase();
  const hay=((el.name||'')+' '+(el.id||'')).toLowerCase();
  const sens=t==='password'||/cc-|card|cvv|cvc|iban|ssn|otp/.test(ac+' '+hay);
  const name=(el.getAttribute('aria-label')||el.innerText||el.placeholder||el.title||el.alt||(t==='submit'||t==='button'?el.value:'')||el.name||'').trim().replace(/\\s+/g,' ').slice(0,80);
  out.push({ref,tag:el.tagName.toLowerCase(),id:(el.id||'').slice(0,80),role:el.getAttribute('role')||'',type:t,name,
   href:el.tagName==='A'?(el.href||'').slice(0,160):undefined, value:(sens||!('value' in el)||t==='file')?undefined:String(el.value||'').slice(0,60),
   sensitive:sens||undefined, checked:el.checked||undefined, disabled:el.disabled||undefined,
   rect:[Math.round(r.x),Math.round(r.y),Math.round(r.width),Math.round(r.height)],
   inView:r.bottom>0&&r.top<innerHeight&&r.right>0&&r.left<innerWidth});
  if(out.length>=max) break;
 }
 root.dataset.mbaN=String(n);
 return {title:document.title, text:(document.body?document.body.innerText:'').slice(0,6000), els:out,
   scroll:{y:Math.round(scrollY),h:document.documentElement.scrollHeight,vh:innerHeight}};
}"""


# Cheap "has this page rendered something yet?" probe used after a navigation. It deliberately
# uses innerText (what snapshot shows) rather than textContent, so an inline <script> bundle does
# not make an empty SPA shell look ready. Called at most every 150 ms until content appears.
PAGE_STATE_JS = """() => {
 const sel='a[href],button,input,select,textarea,summary,[role=button],[role=link],[role=checkbox],[role=tab],[role=menuitem],[role=textbox],[role=combobox],[onclick],[contenteditable=""],[contenteditable=true]';
 let els=0;
 for (const el of document.querySelectorAll(sel)) {
  const r=el.getBoundingClientRect(), cs=getComputedStyle(el);
  if (r.width>=2 && r.height>=2 && cs.visibility!=='hidden' && cs.display!=='none') els++;
  if (els>=250) break;
 }
 let text='';
 try { text=(document.body?document.body.innerText:'').trim(); } catch (e) {}
 return {readyState:document.readyState, title:(document.title||'').slice(0,200),
   textLen:text.length, text:text.slice(0,400), els, hidden:!!document.hidden, url:location.href};
}"""


# Re-attach an old ref to the element it described, but only on a confident unique match.
# This fixes "ref went stale after a small DOM re-render" without ever clicking a guess: when
# two elements score equally we return `ambiguous` and the caller asks for a fresh snapshot.
REF_RESOLVE_JS = """([ref, sig, attach]) => {
 const sel='a[href],button,input,select,textarea,summary,[role=button],[role=link],[role=checkbox],[role=tab],[role=menuitem],[role=textbox],[role=combobox],[onclick],[contenteditable=""],[contenteditable=true]';
 const norm=s=>String(s||'').trim().replace(/\\s+/g,' ').slice(0,80);
 const scored=[];
 for (const el of document.querySelectorAll(sel)) {
  const r=el.getBoundingClientRect(), cs=getComputedStyle(el);
  if (r.width<2||r.height<2||cs.visibility==='hidden'||cs.display==='none') continue;
  const t=(el.type||'').toLowerCase();
  const name=norm(el.getAttribute('aria-label')||el.innerText||el.placeholder||el.title||el.alt||((t==='submit'||t==='button')?el.value:'')||el.name);
  let s=0;
  if (sig.id && el.id===sig.id) s+=5;
  if (sig.tag && el.tagName.toLowerCase()===sig.tag) s+=1;
  if (sig.type && t===sig.type) s+=1;
  if (sig.role && (el.getAttribute('role')||'')===sig.role) s+=1;
  if (sig.name && name===sig.name) s+=4;
  if (sig.href && el.tagName==='A' && el.href===sig.href) s+=4;
  if (s>=5) scored.push([s, el, name]);
 }
 if (!scored.length) return null;
 scored.sort((a,b)=>b[0]-a[0]);
 if (scored.length>1 && scored[0][0]===scored[1][0])
   return {ambiguous: scored.slice(0,3).map(([,el,nm])=>nm||el.tagName.toLowerCase())};
 const el=scored[0][1];
 const target=String(attach===undefined ? ref : attach);
 if (target===String(ref)) document.querySelectorAll(`[data-mba-ref="${ref}"]`).forEach(e=>e.removeAttribute('data-mba-ref'));
 el.setAttribute('data-mba-ref', target);
 return {ok:true, ref:target, tag:el.tagName.toLowerCase(), name:scored[0][2]};
}"""
