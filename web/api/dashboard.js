const crypto = require('node:crypto');
const OWNER = process.env.GITHUB_OWNER || 'Shyam-Works', REPO = process.env.GITHUB_REPO || 'stock-intelligence-india', WORKFLOW = 'stock-intelligence.yml';
const TERMINAL = new Set(['COMPLETED','COMPLETED_WITH_WARNINGS']);
const FIELDS = 'run_id,status,progress_percent,active_stage,total_stages,completed_stages,started_at,finished_at,updated_at,window_start,window_end,market_session,elapsed_seconds,universe_count,swing_count,unusual_activity_count,long_term_count,watchlist_count,prompt_characters,prompt_path,stages,warnings';
const COOKIE = 'si_session';
class HttpError extends Error { constructor(status,message){super(message); this.status=status;} }
function config(){
  const password=process.env.DASHBOARD_PASSWORD || '';
  if(password.length<12) throw new HttpError(503,'Dashboard password is not configured (minimum 12 characters).');
  const secret=process.env.DASHBOARD_SESSION_SECRET || '';
  if(secret.length<32 || secret===password) throw new HttpError(503,'Dashboard session secret is not configured (minimum 32 characters, distinct from password).');
  const sessionKey=crypto.createHmac('sha256',secret).update('stock-intelligence-login:'+password).digest('hex');
  return {password,sessionKey, url:process.env.SUPABASE_URL || '', key:process.env.SUPABASE_SECRET_KEY || '', token:process.env.GITHUB_SCAN_TOKEN || ''};
}
function equal(a,b){return crypto.timingSafeEqual(crypto.createHash('sha256').update(String(a)).digest(),crypto.createHash('sha256').update(String(b)).digest());}
function signature(exp,password){return crypto.createHmac('sha256',password).update('stock-intelligence-session:'+exp).digest('hex');}
function issue(password,now=Date.now()){const exp=Math.floor(now/1000)+7*86400;return `${exp}.${signature(exp,password)}`;}
function authorized(req,password,now=Date.now()){
  const raw=(req.headers.cookie||'').split(';').map(s=>s.trim()).find(s=>s.startsWith(COOKIE+'='));
  if(!raw)return false;
  const [exp,sig,...extra]=raw.slice(COOKIE.length+1).split('.');
  return !extra.length && /^\d{10}$/.test(exp) && /^[a-f0-9]{64}$/.test(sig||'') && Number(exp)>now/1000 && equal(sig,signature(exp,password));
}
function cookie(value,maxAge){return `${COOKIE}=${value}; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=${maxAge}`;}
function validatePost(req){if(req.headers['x-si-request']!=='1' || !String(req.headers['content-type']||'').startsWith('application/json'))throw new HttpError(403,'Invalid request.');}
async function upstream(url,opts,label){
  let res;
  try{res=await fetch(url,{...opts,redirect:'error',signal:AbortSignal.timeout(12000)});}catch{throw new HttpError(502,label+' connection failed.');}
  if(!res.ok) throw new HttpError(502,label+' HTTP '+res.status+'.');
  return res;
}
async function sb(c,path,params,options={}){
  if(!/^https:\/\/[a-z0-9]+\.supabase\.co$/.test(c.url)||!c.key.startsWith('sb_secret_'))throw new HttpError(503,'Supabase server configuration missing.');
  const url=c.url+path+(params?'?'+new URLSearchParams(params):'');
  return upstream(url,{...options,headers:{apikey:c.key,...options.headers}},'Supabase');
}
async function loginAllowed(c){
  const r=await sb(c,'/rest/v1/rpc/si_login_attempt',null,{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
  const allowed=await r.json();
  if(typeof allowed!=='boolean')throw new HttpError(502,'Login protection unavailable.');
  return allowed;
}
async function gh(c,path,options={}){
  if(!c.token)throw new HttpError(503,'GitHub scan token missing.');
  return upstream(`https://api.github.com/repos/${OWNER}/${REPO}${path}`,{...options,headers:{Authorization:`Bearer ${c.token}`,Accept:'application/vnd.github+json','Content-Type':'application/json','X-GitHub-Api-Version':'2022-11-28'}},'GitHub');
}
const workflowPath=`/actions/workflows/${WORKFLOW}`;
async function githubRuns(c){let r=await gh(c,workflowPath+'/runs?per_page=20&event=workflow_dispatch'); return (await r.json()).workflow_runs||[];}
function activeRuns(runs){return runs.filter(r=>r.status!=='completed');}
function publicRun(r){return {id:String(r.id),attempt:r.run_attempt,status:r.status,conclusion:r.conclusion,created_at:r.created_at,html_url:r.html_url};}
function reconcile(row,runs){
  if(!row||row.status!=='RUNNING')return row;
  const run=runs.find(r=>`${r.id}-${r.run_attempt}`===row.run_id);
  if(run?.status==='completed')return {...row,status:'INTERRUPTED',active_stage:null,warnings:[...(row.warnings||[]),'GitHub finished without a final database update. Check the workflow log.']};
  return row;
}
async function dashboard(c){
  const historyPromise=sb(c,'/rest/v1/scan_runs',{select:FIELDS,order:'started_at.desc',limit:'20',run_id:'not.like.probe-*'}).then(r=>r.json());
  const resultPromise=sb(c,'/rest/v1/scan_runs',{select:FIELDS+',summary',status:'in.(COMPLETED,COMPLETED_WITH_WARNINGS)',prompt_path:'not.is.null',order:'started_at.desc',limit:'1'}).then(r=>r.json());
  const ghPromise=githubRuns(c).then(r=>({runs:r})).catch(e=>({runs:[],error:e.message}));
  const [history,results,ghState]=await Promise.all([historyPromise,resultPromise,ghPromise]);
  const runs=ghState.runs;
  return {history:history.map(r=>reconcile(r,runs)),latest:reconcile(history[0]||null,runs),result:results[0]||null,active:activeRuns(runs).map(publicRun),github: runs.slice(0,3).map(publicRun),github_error:ghState.error||null};
}
async function prompt(c,id){
  if(!/^[a-zA-Z0-9-]{1,100}$/.test(id))throw new HttpError(400,'Invalid run ID.');
  const rows=await (await sb(c,'/rest/v1/scan_runs',{select:'status,prompt_path',run_id:'eq.'+id,limit:'1'})).json();
  const row=rows[0];
  if(!row||!TERMINAL.has(row.status)||row.prompt_path!==`reports/${id}.txt`)throw new HttpError(404,'Completed prompt not available.');
  return (await sb(c,`/storage/v1/object/authenticated/stock-intelligence/reports/${id}.txt`)).text();
}
async function dispatch(c,refresh){
  const runs=await githubRuns(c);
  if(activeRuns(runs).length)throw new HttpError(409,'A workflow is already queued or running.');
  await gh(c,workflowPath+'/dispatches',{method:'POST',body:JSON.stringify({ref:'main',inputs:{run_live_scan:true,test_supabase:true,refresh_universe:refresh===true}})});
  return {accepted:true};
}
async function handler(req,res){
  res.setHeader('Cache-Control','private, no-store');res.setHeader('X-Content-Type-Options','nosniff');
  try{
    const c=config(), action=String(req.query.action||'status');
    if(req.method==='POST')validatePost(req);
    if(req.method==='POST'&&action==='login'){
      if(!await loginAllowed(c))throw new HttpError(429,'Too many login attempts. Wait five minutes and try again.');
      if(typeof req.body?.password!=='string'||!equal(req.body.password,c.password))throw new HttpError(401,'Incorrect password.');
      res.setHeader('Set-Cookie',cookie(issue(c.sessionKey),7*86400));return res.status(200).json({ok:true});
    }
    if(!authorized(req,c.sessionKey))throw new HttpError(401,'Sign in required.');
    if(req.method==='POST'&&action==='logout'){res.setHeader('Set-Cookie',cookie('',0));return res.status(200).json({ok:true});}
    if(req.method==='GET'&&action==='status')return res.status(200).json(await dashboard(c));
    if(req.method==='GET'&&action==='prompt')return res.status(200).json({prompt:await prompt(c,String(req.query.run_id||''))});
    if(req.method==='POST'&&action==='scan')return res.status(202).json(await dispatch(c,req.body?.refresh));
    throw new HttpError(405,'Unsupported request.');
  }catch(e){return res.status(e instanceof HttpError?e.status:500).json({error:e instanceof HttpError?e.message:'Unexpected server error.'});}
}
module.exports=handler;
module.exports._test={issue,authorized,validatePost,reconcile,activeRuns,dispatch,prompt,config,loginAllowed};
