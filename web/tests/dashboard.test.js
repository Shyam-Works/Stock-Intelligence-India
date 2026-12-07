const {test}=require('node:test');const assert=require('node:assert/strict');const api=require('../api/dashboard');const {issue,authorized,validatePost,reconcile,activeRuns,dispatch,prompt}=api._test;
const password='a'.repeat(40), now=Date.parse('2026-11-25T00:00:00Z');
test('valid signed session and rotation',()=>{const token=issue(password,now);assert(authorized({headers:{cookie:'si_session='+token}},password,now));assert(!authorized({headers:{cookie:'si_session='+token}},'b'.repeat(40),now));});
test('expired or forged cookie rejected',()=>{const token=issue(password,now);assert(!authorized({headers:{cookie:'si_session='+token}},password,now+8*86400000));assert(!authorized({headers:{cookie:'si_session='+token.slice(0,-1)+'Z'}},password,now));assert(!authorized({headers:{}},password,now));});
test('POST requires same-origin custom request header',()=>{assert.throws(()=>validatePost({headers:{'content-type':'application/json'}}));assert.doesNotThrow(()=>validatePost({headers:{'content-type':'application/json','x-si-request':'1'}}));});
test('interrupted run does not look like completed scan',()=>{const r={run_id:'123-1',status:'RUNNING'};assert.equal(reconcile(r,[{id:123,run_attempt:1,status:'completed'}]).status,'INTERRUPTED');assert.equal(reconcile(r,[{id:123,run_attempt:2,status:'completed'}]).status,'RUNNING');});
test('active workflow selection',()=>{assert.equal(activeRuns([{status:'completed'},{status:'queued'},{status:'in_progress'}]).length,2);});
test('dispatch refuses active run and sends exact inputs otherwise',async(t)=>{let calls=[];let active=true;t.mock.method(globalThis,'fetch',async(url,opts)=>{calls.push([url,opts]);return url.endsWith('/dispatches')?new Response(null,{status:204}):Response.json({workflow_runs:active?[{status:'queued'}]:[]});});await assert.rejects(dispatch({token:'test'},false),e=>e.status===409);assert.equal(calls.length,1);active=false;await dispatch({token:'test'},true);assert.deepEqual(JSON.parse(calls.at(-1)[1].body),{ref:'main',inputs:{run_live_scan:true,test_supabase:true,refresh_universe:true}});});
test('prompt path cannot be substituted or traversed',async(t)=>{const c={url:'https://abc.supabase.co',key:'sb_secret_test'};t.mock.method(globalThis,'fetch',async()=>Response.json([{status:'COMPLETED',prompt_path:'state/latest.zip'}]));await assert.rejects(prompt(c,'../secret'),e=>e.status===400);await assert.rejects(prompt(c,'123-1'),e=>e.status===404);});
test('authorized prompt lookup reads exact private path',async(t)=>{let paths=[];t.mock.method(globalThis,'fetch',async(url,opts)=>{paths.push(url);assert.equal(opts.headers.apikey,'sb_secret_test');return paths.length===1?Response.json([{status:'COMPLETED_WITH_WARNINGS',prompt_path:'reports/123-1.txt'}]):new Response('test research');});assert.equal(await prompt({url:'https://abc.supabase.co',key:'sb_secret_test'},'123-1'),'test research');assert(paths[1].endsWith('/storage/v1/object/authenticated/stock-intelligence/reports/123-1.txt'));});

test('shorter password needs independent session signing key and rotation invalidates cookies',()=>{
  const before={...process.env};
  try{
    process.env.DASHBOARD_PASSWORD='example-passphrase';
    delete process.env.DASHBOARD_SESSION_SECRET;
    assert.throws(()=>api._test.config(),e=>e.status===503);
    process.env.DASHBOARD_SESSION_SECRET='s'.repeat(43);
    const c=api._test.config();
    const token=issue(c.sessionKey,now), req={headers:{cookie:'si_session='+token}};
    assert(authorized(req,c.sessionKey,now));
    assert(!authorized(req,c.password,now));
    process.env.DASHBOARD_PASSWORD='different-passphrase';
    assert(!authorized(req,api._test.config().sessionKey,now));
    process.env.DASHBOARD_PASSWORD='short';
    assert.throws(()=>api._test.config(),e=>e.status===503);
  }finally{for(const k of ['DASHBOARD_PASSWORD','DASHBOARD_SESSION_SECRET']){if(before[k]===undefined)delete process.env[k];else process.env[k]=before[k];}}
});
test('rate limiter respects database decision and fails closed',async(t)=>{
  let result=true;
  t.mock.method(globalThis,'fetch',async(url,opts)=>{assert(url.endsWith('/rest/v1/rpc/si_login_attempt'));assert.equal(opts.method,'POST');assert.equal(opts.headers.apikey,'sb_secret_test');return Response.json(result);});
  const c={url:'https://abc.supabase.co',key:'sb_secret_test'};
  assert.equal(await api._test.loginAllowed(c),true);result=false;assert.equal(await api._test.loginAllowed(c),false);result={};await assert.rejects(api._test.loginAllowed(c),e=>e.status===502);
});
