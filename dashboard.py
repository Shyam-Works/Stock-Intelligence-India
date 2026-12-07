"""Local-only scan dashboard. Run: python dashboard.py. Not a cloud server."""
import json
import secrets
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT=Path(__file__).resolve().parent; REPORTS=ROOT/'reports'; STATUS=REPORTS/'scan_status.json'; PROMPT=REPORTS/'latest_prompt.txt'
HOST='127.0.0.1'; PORT=8765; TOKEN=secrets.token_urlsafe(32); lock=threading.Lock(); job=None; initial_stamp=None
HTML=r'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Stock Intelligence India</title><style>
:root{color-scheme:light dark;font:16px system-ui;--accent:#28785d}*{box-sizing:border-box}body{margin:0;background:light-dark(#f4f6f8,#10151c);color:light-dark(#1d2836,#e6edf5)}main{max-width:760px;margin:38px auto;padding:0 18px}h1{font-size:30px;margin:0 0 8px}p{line-height:1.55}section{background:light-dark(white,#1a2330);border:1px solid light-dark(#dbe2e8,#364152);border-radius:15px;padding:20px;margin:16px 0}small{opacity:.72}button{font:inherit;font-weight:600;padding:12px 16px;border-radius:9px;cursor:pointer;border:1px solid #738492;background:transparent;color:inherit}button.primary{background:var(--accent);border:0;color:white}button:disabled{opacity:.4;cursor:default}.row{display:flex;flex-wrap:wrap;gap:10px;align-items:center}.split{justify-content:space-between}progress{width:100%;height:18px;accent-color:var(--accent)}ol{padding-left:24px;line-height:1.9}li.done{color:light-dark(#1c6c51,#8bd2b6)}li.active{font-weight:700}pre{white-space:pre-wrap;word-break:break-word;max-height:230px;overflow:auto;font-size:12px}#message{white-space:pre-wrap}textarea{width:100%;min-height:120px}footer{font-size:13px;opacity:.8}@media(max-width:500px){main{margin:20px auto}.row button{width:100%}}
</style><main><small>PERSONAL RESEARCH • NSE INDIA • LOCAL</small><h1>Stock Intelligence India</h1><p>Scans NIFTY 500 stocks for the last 24 hours of price, volume, delivery and F&amp;O activity, plus news and fundamentals. <b>1.</b> Run a scan (best after 4:00 PM IST). <b>2.</b> Copy the prompt. <b>3.</b> Paste it into ChatGPT with web search on. No trades are executed.</p><section><div class="row split"><b id="state">Ready</b><b id="percent">0%</b></div><progress id="bar" max="100" value="0"></progress><p id="detail">Start a scan to generate a new research prompt.</p><div class="row"><button class="primary" id="run">Run scan</button><button id="refresh">Refresh stock list + scan</button></div><ol id="stages"></ol><div id="message" role="status"></div></section><section><h2>Research prompt</h2><p id="promptInfo">Available after a successful scan.</p><div class="row"><button id="copy" disabled>Copy Research Prompt</button></div><textarea id="fallback" hidden readonly aria-label="Research prompt"></textarea></section><section><h2>Scan log</h2><pre id="logs">No active scan.</pre></section><footer>Progress counts completed stages, not elapsed time. Yahoo Finance data can be delayed; NSE end-of-day files appear in the evening. Signals are research leads, not recommendations or investment advice.</footer></main><script>
const token='__TOKEN__',el=id=>document.getElementById(id);const stageList=['universe','market_data','indicators','patterns','anomalies','intraday','fundamental_screen','options','intelligence','fundamentals','institutional','ranking','validation','backtesting','performance','prompt_generator'];
async function start(refresh){el('run').disabled=el('refresh').disabled=el('copy').disabled=true;try{let r=await fetch('/start',{method:'POST',headers:{'Content-Type':'application/json','X-Scan-Token':token},body:JSON.stringify({refresh})});let d=await r.json();if(!r.ok)throw Error(d.error||'Unable to start');el('message').textContent='Starting scan…';}catch(e){el('message').textContent=e.message;}await poll();}
async function poll(){try{let r=await fetch('/status',{cache:'no-store'}),d=await r.json();let busy=d.running||d.status==='RUNNING';el('state').textContent=(d.status||'READY').replaceAll('_',' ');el('bar').value=d.progress_percent||0;el('percent').textContent=(d.progress_percent||0)+'%';el('detail').textContent=d.active_stage?(d.status==='FAILED'?'Failed at: ':'Active: ')+d.active_stage.replaceAll('_',' '):d.market_session?'Completed NSE session: '+d.market_session:'Scan is not running.';if(d.window_start&&d.window_end)el('detail').textContent+=' | Window: '+new Date(d.window_start).toLocaleString('en-IN',{timeZone:'Asia/Kolkata'})+' – '+new Date(d.window_end).toLocaleString('en-IN',{timeZone:'Asia/Kolkata'})+' IST';el('run').disabled=el('refresh').disabled=busy;el('copy').disabled=!d.prompt_ready;el('promptInfo').textContent=d.prompt_ready?(d.prompt_characters||'')+' characters • ready to paste directly into ChatGPT':'No new completed prompt available from this scan.';el('message').textContent=[d.error,...(d.warnings||[])].filter(Boolean).join('\n');el('logs').textContent=d.log||'No active scan.';let list=el('stages');list.replaceChildren();let complete=new Set((d.stages||[]).map(s=>s.name));for(let name of stageList){if(name==='universe'&&!complete.has(name)&&name!==d.active_stage&&d.total_stages===15)continue;let li=document.createElement('li');li.textContent=name.replaceAll('_',' ')+(complete.has(name)?' — complete':name===d.active_stage?(d.status==='FAILED'?' — failed':busy?' — running':''):'');li.className=complete.has(name)?'done':name===d.active_stage?'active':'';list.append(li);}}catch(e){el('message').textContent='Unable to read local scan status.';}}
el('run').onclick=()=>start(false);el('refresh').onclick=()=>start(true);el('copy').onclick=async()=>{try{let r=await fetch('/prompt');if(!r.ok)throw Error('Prompt is not ready');let text=await r.text();try{await navigator.clipboard.writeText(text);el('message').textContent='Copied to clipboard.';}catch{let t=el('fallback');t.hidden=false;t.value=text;t.select();el('message').textContent='Select and copy the prompt manually.';}}catch(e){el('message').textContent=e.message;}};poll();setInterval(poll,2000);
</script>'''

def status():
    with lock:
        try: d=json.loads(STATUS.read_text(encoding='utf-8'))
        except (OSError,ValueError): d={'status':'READY'}
        running=job is not None and job.poll() is None
        stamp=STATUS.stat().st_mtime_ns if STATUS.exists() else None
        if job is not None and stamp==initial_stamp:
            d={'status':'STARTING' if running else 'FAILED','error':None if running else 'Scan exited before reporting status. Check terminal log.'}
        elif job is not None and not running and job.returncode!=0 and d.get('status')=='RUNNING':
            d['status']='FAILED'; d['error']='Scan process exited unexpectedly.'
        # Stale lock after an abnormal exit requires operator inspection.
        if not running and d.get('status')=='RUNNING' and not (REPORTS/'.scan.lock').exists(): d['status']='FAILED'; d['error']='No active scan lock.'
        d['running']=running; d['prompt_ready']=not running and d.get('status') in ('COMPLETED','COMPLETED_WITH_WARNINGS') and PROMPT.exists()
        try:
            with (REPORTS/'dashboard_scan.log').open('rb') as f:
                f.seek(0,2); f.seek(max(0,f.tell()-6000)); d['log']=f.read().decode('utf-8',errors='replace')
        except OSError: pass
        return d

class Handler(BaseHTTPRequestHandler):
    def send(self,code,body,kind='application/json; charset=utf-8'):
        if not isinstance(body,bytes): body=json.dumps(body,ensure_ascii=False).encode('utf-8')
        self.send_response(code); self.send_header('Content-Type',kind); self.send_header('Content-Length',str(len(body))); self.send_header('Cache-Control','no-store'); self.send_header('X-Content-Type-Options','nosniff'); self.end_headers(); self.wfile.write(body)
    def valid_host(self): return self.headers.get('Host') in (f'{HOST}:{PORT}',f'localhost:{PORT}')
    def do_GET(self):
        if not self.valid_host(): return self.send(403,{'error':'Local host only'})
        path=urlparse(self.path).path
        if path=='/': return self.send(200,HTML.replace('__TOKEN__',TOKEN).encode('utf-8'),'text/html; charset=utf-8')
        if path=='/status': return self.send(200,status())
        if path=='/prompt':
            if not status()['prompt_ready']: return self.send(409,{'error':'No completed prompt'})
            return self.send(200,PROMPT.read_bytes(),'text/plain; charset=utf-8')
        return self.send(404,{'error':'Not found'})
    def do_POST(self):
        global job,initial_stamp
        if not self.valid_host() or self.headers.get('X-Scan-Token')!=TOKEN or self.headers.get('Origin') not in (f'http://{HOST}:{PORT}',f'http://localhost:{PORT}'): return self.send(403,{'error':'Local session required'})
        if self.path!='/start': return self.send(404,{'error':'Not found'})
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=1000: raise ValueError()
            request=json.loads(self.rfile.read(size)); refresh=request.get('refresh') is True
        except (ValueError,TypeError,AttributeError): return self.send(400,{'error':'Invalid request'})
        with lock:
            if (job and job.poll() is None) or (REPORTS/'.scan.lock').exists(): return self.send(409,{'error':'Scan already running or lock requires inspection'})
            initial_stamp=STATUS.stat().st_mtime_ns if STATUS.exists() else None
            args=[sys.executable,'-u','main.py']+(['--refresh-universe'] if refresh else [])
            with (REPORTS/'dashboard_scan.log').open('wb') as f: job=subprocess.Popen(args,cwd=ROOT,stdout=f,stderr=subprocess.STDOUT)
        return self.send(202,{'status':'STARTING'})

if __name__=='__main__':
    REPORTS.mkdir(exist_ok=True); server=ThreadingHTTPServer((HOST,PORT),Handler); url=f'http://{HOST}:{PORT}'; print('Local dashboard:',url,flush=True); webbrowser.open(url)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()
