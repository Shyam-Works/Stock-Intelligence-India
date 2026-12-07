"""Sampled SEC 13F comparison by CUSIP and share class, never real-time order flow."""
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from datetime import datetime, timezone
import requests
from .intelligence import get_json, SEC_HEADERS
ROOT=Path(__file__).resolve().parents[1]; DATA=ROOT/'data'

def holdings(xml):
    root=ET.fromstring(xml); result={}
    for el in root.iter():
        if el.tag.split('}')[-1]!='infoTable': continue
        d={x.tag.split('}')[-1]:(x.text or '').strip() for x in el.iter() if len(x)==0}
        if d.get('putCall') or d.get('sshPrnamtType')!='SH' or not d.get('cusip'): continue
        key=(d['cusip'].upper(),d.get('titleOfClass','').upper()); shares=int(d['sshPrnamt']); item=result.setdefault(key,{'issuer':d.get('nameOfIssuer'),'shares':0}); item['shares']+=shares
    if not result: raise ValueError('No supported share positions in information table')
    return result

def compare(old,new):
    rows=[]
    for key in sorted(old.keys()|new.keys()):
        a=old.get(key,{}); b=new.get(key,{}); before=a.get('shares',0); after=b.get('shares',0)
        if before==after: continue
        rows.append({'cusip':key[0],'share_class':key[1],'issuer':b.get('issuer') or a.get('issuer'),'previous_shares':before,'current_shares':after,'share_change':after-before,'change_type':'NEW_REPORTED' if not before else 'NO_LONGER_REPORTED' if not after else 'INCREASE' if after>before else 'DECREASE'})
    return rows

def manager(cik):
    payload,error=get_json(f'https://data.sec.gov/submissions/CIK{str(cik).zfill(10)}.json',SEC_HEADERS,pace=.3)
    if error or not payload: raise RuntimeError(error or 'No SEC submissions')
    d=payload['filings']['recent']; entries=[{k:d[k][i] for k in ('form','reportDate','filingDate','accessionNumber','primaryDocument')} for i,form in enumerate(d['form']) if form in ('13F-HR','13F-HR/A') and d['reportDate'][i]]
    periods=sorted({x['reportDate'] for x in entries if x['form']=='13F-HR'},reverse=True)[:2]
    if len(periods)<2: raise ValueError('Two original 13F-HR periods unavailable')
    if any(x['form']=='13F-HR/A' and x['reportDate'] in periods for x in entries): raise ValueError('Amended filing present; manual reconciliation required')
    tables=[]; filings=[]
    for period in periods:
        matches=[x for x in entries if x['reportDate']==period and x['form']=='13F-HR']
        if len(matches)!=1: raise ValueError('Ambiguous filings for period')
        f=matches[0]; base=f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{f['accessionNumber'].replace('-','')}/"; index,err=get_json(base+'index.json',SEC_HEADERS,pace=.3)
        if err or not index: raise RuntimeError(err or 'No filing index')
        candidates=[x['name'] for x in index['directory']['item'] if x['name'].lower().endswith('.xml') and x['name']!=f['primaryDocument'] and '/' not in x['name']]
        found=[]
        for name in candidates[:20]:
            response=requests.get(base+name,headers=SEC_HEADERS,timeout=45); response.raise_for_status()
            import time; time.sleep(.3)
            try: parsed=holdings(response.content)
            except (ValueError,ET.ParseError,KeyError): continue
            found.append((name,parsed))
        if len(found)!=1: raise ValueError('No unique supported information table')
        name,table=found[0]; tables.append(table); filings.append({**f,'information_table_url':base+name})
    # Quarter adjacency: do not compare skipped quarters as if adjacent.
    a,b=(datetime.fromisoformat(x) for x in periods)
    if not 80 <= (a-b).days <= 100: raise ValueError('Nonconsecutive reporting periods')
    return {'cik':str(cik),'name':payload.get('name'),'status':'AVAILABLE','filings':filings,'changes':compare(tables[1],tables[0])}

def normalized_issuer(value):
    words=re.findall(r'[A-Z0-9]+',str(value or '').upper())
    while words and words[-1] in {'INC','INCORPORATED','CORP','CORPORATION','CO','COMPANY','LTD','LIMITED','PLC'}: words.pop()
    return ' '.join(words)


def tentative_matches(results, universe):
    names={}
    for row in universe:
        name=normalized_issuer(row.get('name'))
        if name: names.setdefault(name,set()).add(row['symbol'])
    out={}
    for manager in results:
        for row in manager.get('changes',[]):
            if row.get('share_class') not in {'COM','COMMON','COMMON STOCK','ORDINARY SHARES','ORD SHS'}: continue
            symbols=names.get(normalized_issuer(row.get('issuer')),set())
            if len(symbols)==1:
                symbol=next(iter(symbols)); out.setdefault(symbol,[]).append({**row,'manager':manager.get('name'),'filings':manager['filings'],'match_status':'UNVERIFIED_ISSUER_NAME_ONLY'})
    return out


def run():
    cfg=json.loads((ROOT/'config/settings.json').read_text())['institutional']; results=[]
    if cfg['enabled']:
        for cik in cfg['manager_ciks']:
            try: results.append(manager(cik))
            except (ValueError,KeyError,TypeError,RuntimeError,requests.RequestException,ET.ParseError) as e: results.append({'cik':str(cik),'status':'UNAVAILABLE','reason':str(e)[:200]})
    # No guessed ticker mapping. User-supplied verified CUSIP mapping only.
    mapping=cfg.get('cusip_to_symbol',{}); matches={}
    for m in results:
        for row in m.get('changes',[]):
            symbol=mapping.get(row['cusip'])
            if symbol: matches.setdefault(symbol,[]).append({**row,'manager':m['name'],'filings':m['filings']})
    universe=json.loads((DATA/'universe.json').read_text())['stocks']
    tentative=tentative_matches(results,universe)
    status='DISABLED' if not cfg['enabled'] else 'SAMPLED_AVAILABLE' if any(x['status']=='AVAILABLE' for x in results) else 'UNAVAILABLE'
    output={'generated_at':datetime.now(timezone.utc).isoformat(),'status':status,'managers':results,'ticker_matches':matches,'tentative_ticker_matches':tentative,'note':'Selected managers only; reported share-count changes may reflect splits, transfers or other changes, not current trades. No options, amended filings, short positions or complete institutional coverage. Verified ticker association requires explicitly verified CUSIP mapping; issuer-name matches are unverified leads only.'}; (DATA/'institutional_intelligence.json').write_text(json.dumps(output,indent=2,allow_nan=False)); print('13F:',status,'manager coverage:',sum(x['status']=='AVAILABLE' for x in results),'/',len(results),'mapped tickers:',len(matches)); return output
if __name__=='__main__': run()
