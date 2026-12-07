'use strict';
const $=id=>document.getElementById(id);
const REPO_ACTIONS='https://github.com/Shyam-Works/stock-intelligence-india/actions';
const categories=[
  ['swing','Swing ideas','swing_score','swing_count','Historical setup plus confirmed momentum in the last 24 hours. Holding period 5–30 trading days.'],
  ['unusual_activity','Unusual activity','anomaly_score','unusual_activity_count','Sharp price, volume or F&O moves in the last 24 hours. Investigate the cause before acting; avoid chasing.'],
  ['long_term','Long-term quality','long_term_score','long_term_count','Profitable, growing companies that pass a basic quality screen. Valuation and sector checks are still needed.'],
  ['watchlist','Watchlist','swing_score','watchlist_count','Setups that are forming but blocked or unconfirmed. Watch only for now.'],
];
const VERIFY={SOURCE_AGREEMENT:['Price check OK','good'],PENDING_CURRENT_SESSION:['NSE file pending','warn'],PRICE_MISMATCH:['Price mismatch','bad'],UNAVAILABLE:['Not verified','warn'],NOT_CHECKED:['Not checked','warn']};
let state=null,timer=null,busy=false,pendingUntil=0,sessionGeneration=0;
function node(tag,text,cls){const e=document.createElement(tag);if(text!==undefined&&text!==null)e.textContent=String(text);if(cls)e.className=cls;return e;}
function ist(t){if(!t)return '—';const d=new Date(t);return Number.isNaN(+d)?'—':d.toLocaleString('en-IN',{timeZone:'Asia/Kolkata',day:'numeric',month:'short',hour:'numeric',minute:'2-digit'});}
function nice(s){return String(s||'—').replaceAll('_',' ').toLowerCase().replace(/^./,c=>c.toUpperCase()).replace(/\bfno\b/g,'F&O').replace(/\bnse\b/g,'NSE');}
function rupees(v){const n=Number(v);return Number.isFinite(n)&&v!==null?'₹'+n.toLocaleString('en-IN',{maximumFractionDigits:2}):'—';}
function pct(v){const n=Number(v);return Number.isFinite(n)&&v!==null?(n>0?'+':'')+n.toFixed(2)+'%':'—';}
async function api(action,body,id){const q=new URLSearchParams({action});if(id)q.set('run_id',id);const r=await fetch('/api/dashboard?'+q,{method:body===undefined?'GET':'POST',cache:'no-store',headers:body===undefined?{}:{'Content-Type':'application/json','X-SI-Request':'1'},body:body===undefined?undefined:JSON.stringify(body)});const data=await r.json().catch(()=>({error:'Server did not return JSON.'}));if(!r.ok){const e=new Error(data.error||'Request failed');e.status=r.status;throw e;}return data;}
function signIn(){sessionGeneration++;clearTimeout(timer);state=null;pendingUntil=0;$('dashboard').hidden=true;$('login').hidden=false;$('logout').hidden=true;$('notice').textContent='';$('promptText').value='';$('promptText').hidden=true;}
function statusClass(s){return /FAILED|INTERRUPTED/.test(s)?'bad':/WARNINGS/.test(s)?'warn':/COMPLETED/.test(s)?'good':'';}
function stockRow(r,scoreKey){
  const row=node('div',undefined,'rankRow');
  const left=node('div','', 'rankMain');
  const title=node('div',undefined,'rankTitle');
  const link=node('a',r.symbol,'symbol');link.href='https://www.nseindia.com/get-quotes/equity?symbol='+encodeURIComponent(r.symbol);link.target='_blank';link.rel='noopener noreferrer';link.title='Open live NSE quote';
  title.append(link,node('span',r.name||'','name'));
  const facts=node('div',undefined,'facts');
  facts.append(node('span','Close '+rupees(r.close)),node('span','Day '+pct(r.daily_change_pct),Number(r.daily_change_pct)>=0?'up':'down'));
  const [label,cls]=VERIFY[r.price_verification]||[nice(r.price_verification),'warn'];facts.append(node('span',label,'chip '+cls));
  left.append(title,facts);
  const blockers=(r.swing_blockers||[]).slice(0,2);if(scoreKey==='swing_score'&&blockers.length)left.append(node('div','Blocked: '+blockers.join('; '),'note'));
  const ev=(r.anomaly_evidence||[])[0];if(scoreKey==='anomaly_score'&&ev)left.append(node('div',nice(ev.type)+(ev.change_pct!=null?' '+pct(ev.change_pct):''),'note'));
  const score=Number(r[scoreKey]);const right=node('div',undefined,'scoreBox');right.append(node('strong',Number.isFinite(score)?Math.round(score):'—'));
  const bar=node('div',undefined,'bar');const fill=node('span');fill.style.width=Math.max(0,Math.min(100,score||0))+'%';bar.append(fill);right.append(bar);
  row.append(left,right);return row;
}
function render(d){state=d;$('login').hidden=true;$('dashboard').hidden=false;$('logout').hidden=false;const latest=d.latest,result=d.result;const running=d.active.length>0;const pending=Date.now()<pendingUntil;if(running)pendingUntil=0;
  const active=d.active[0];const currentMatches=active&&latest&&latest.run_id===`${active.id}-${active.attempt}`;const waiting=(running&&!currentMatches)||(!running&&pending);const live=waiting?null:latest;
  const status=waiting?'QUEUED / STARTING':(live?.status||'READY');$('status').textContent=nice(status);$('status').className=statusClass(status);
  const pctDone=waiting?0:Number(live?.progress_percent||0);$('percent').textContent=pctDone+'%';$('progress').value=pctDone;
  $('stage').textContent=waiting?'Waiting for a GitHub runner to start…':live?.active_stage?'Working on: '+nice(live.active_stage):running?'':'Idle. Press "Run scan" to start.';
  $('window').textContent=live?.window_start?`Research window: ${ist(live.window_start)} → ${ist(live.window_end)} IST`:'';
  $('scan').disabled=busy||running||pending||!!d.github_error;$('refresh').disabled=$('scan').disabled;$('notice').textContent=d.github_error?'GitHub status unavailable; scan button disabled. '+d.github_error:'';
  $('stages').replaceChildren(...(live?.stages||[]).map(x=>node('li',`${nice(x.name)} — ${nice(x.status)}${x.seconds?` (${Math.round(x.seconds)}s)`:''}`)));
  const warns=live?.warnings||[];$('warnings').replaceChildren(...warns.map(x=>node('li',x)));if(live?.status==='FAILED')$('warnings').append(node('li','Scan failed. Open the GitHub Actions log for details.'));$('warnCount').textContent=warns.length?warns.length+' warning'+(warns.length>1?'s':''):'';
  $('workflow').href=active?.html_url||d.github[0]?.html_url||REPO_ACTIONS;
  $('resultDate').textContent=result?`Finished ${ist(result.finished_at)} IST · NSE session ${result.market_session||'—'}`:'No completed scan yet';
  $('metrics').replaceChildren(...[['Stocks scanned',result?.universe_count],['Swing ideas',result?.swing_count],['Unusual activity',result?.unusual_activity_count],['Long-term',result?.long_term_count]].map(([label,value])=>{const e=node('div',undefined,'metric');e.append(node('span',label,'muted'),node('strong',value??'—'));return e;}));
  $('copy').disabled=!result?.prompt_path;$('preview').disabled=!result?.prompt_path;
  $('promptMeta').textContent=result?`${(result.prompt_characters??0).toLocaleString('en-IN')} characters · ${nice(result.status)} · paste into ChatGPT with web search on`:'Finish a scan to generate a prompt.';
  $('rankings').replaceChildren(...categories.map(([key,label,score,count,help])=>{const e=node('article',undefined,'panel list');const head=node('div',undefined,'listHead');head.append(node('h3',label),node('span',result?.[count]??'—','count'));e.append(head,node('p',help,'muted small'));const rows=result?.summary?.rankings?.[key]||[];if(!rows.length)e.append(node('p','Nothing qualified in the latest scan. That is a valid result.','empty'));for(const r of rows)e.append(stockRow(r,score));return e;}));
  $('history').replaceChildren(...d.history.map(r=>{const tr=node('tr');const s=node('td');s.append(node('span',nice(r.status),'chip '+statusClass(r.status||'')));tr.append(node('td',ist(r.started_at)),s,node('td',r.universe_count??'—'));const cell=node('td');if(r.prompt_path&&['COMPLETED','COMPLETED_WITH_WARNINGS'].includes(r.status)){const b=node('button','View','subtle');b.addEventListener('click',()=>showPrompt(r.run_id,false));cell.append(b);}else cell.textContent='—';tr.append(cell);return tr;}));
}
async function poll(){clearTimeout(timer);const generation=sessionGeneration;if(document.hidden){timer=setTimeout(poll,60000);return;}try{const data=await api('status');if(generation!==sessionGeneration)return;render(data);}catch(e){if(generation!==sessionGeneration)return;if(e.status===401){signIn();return;}$('notice').textContent=e.message;}timer=setTimeout(poll,state?.active?.length||Date.now()<pendingUntil?8000:60000);}
$('loginForm').addEventListener('submit',async e=>{e.preventDefault();$('loginError').textContent='';try{await api('login',{password:$('password').value});$('password').value='';poll();}catch(err){$('loginError').textContent=err.message;}});
$('logout').addEventListener('click',async()=>{try{await api('logout',{});signIn();}catch(e){$('notice').textContent=e.message;}});
async function scan(refresh){if(busy)return;busy=true;$('scan').disabled=true;$('refresh').disabled=true;try{await api('scan',{refresh});pendingUntil=Date.now()+120000;$('notice').textContent='Scan requested. Waiting for the GitHub runner to start.';}catch(e){busy=false;await poll();$('notice').textContent=e.message;return;}busy=false;poll();}
$('scan').addEventListener('click',()=>scan(false));$('refresh').addEventListener('click',()=>scan(true));
async function showPrompt(id,copy){if(!id)return;try{const data=await api('prompt',undefined,id);$('promptText').value=data.prompt;$('promptText').hidden=false;if(copy){try{await navigator.clipboard.writeText(data.prompt);$('notice').textContent='Prompt copied. Paste it into ChatGPT with web search on.';}catch{$('promptText').focus();$('promptText').select();$('notice').textContent='Clipboard unavailable. The prompt is selected below; copy it manually.';}}else $('promptText').scrollIntoView({block:'center'});}catch(e){$('notice').textContent=e.message;}}
$('copy').addEventListener('click',()=>showPrompt(state?.result?.run_id,true));$('preview').addEventListener('click',()=>showPrompt(state?.result?.run_id,false));poll();
