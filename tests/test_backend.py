import json
import unittest
from unittest.mock import patch
from datetime import datetime,timezone,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import pandas as pd
from src import anomalies, options, fundamentals, ranking, institutional, fundamental_screen
import main

class BackendTests(unittest.TestCase):
    def test_nanosecond(self):
        self.assertEqual(options.timestamp('2026-11-24T18:56:20.022909821Z').nanosecond,821)
    def test_identical_options_prints(self):
        t=(options.END-timedelta(minutes=1)).isoformat()
        contract={'symbol':'TEST','type':'call','strike':100,'expiration':'2027-01-01','multiplier':100}
        trade={'p':5,'s':300,'t':t,'x':'Z','c':'I'}
        valid,large,dup=options.analyze_transactions(contract,[trade,dict(trade),{**trade,'i':'separate'}]); self.assertEqual((len(valid),len(large),dup),(2,2,1)); self.assertEqual(valid[0]['premium'],150000)
    def test_empty_contract_page(self):
        with patch.object(options,'get_json',return_value={'option_contracts':[]}):
            self.assertEqual(options.get_contracts('X')[0],{})
    def test_calendar_early_close_and_sunday(self):
        cal={'2026-11-27':{'open':'09:30','close':'13:00'},'2026-11-30':{'open':'09:30','close':'16:00'}}
        self.assertEqual(anomalies.classify_session(pd.Timestamp('2026-11-27T19:00:00Z'),cal),'AFTER_HOURS')
        self.assertEqual(anomalies.classify_session(pd.Timestamp('2026-11-30T02:00:00Z'),cal),'OVERNIGHT')
        self.assertEqual(anomalies.classify_session(pd.Timestamp('2026-11-28T02:00:00Z'),cal),'CLOSED_OR_UNKNOWN')
    def test_afterhours_reference(self):
        history=pd.DataFrame([{'date':'2026-11-23','close':100}]); snap={'latestTrade':{'p':110,'t':'2026-11-24T21:05:00Z'}}
        cal={'2026-11-23':{'open':'09:30','close':'16:00'},'2026-11-24':{'open':'09:30','close':'16:00'}}
        with patch.object(anomalies,'extract_trade',return_value={'price':110,'timestamp':pd.Timestamp('2026-11-24T21:05:00Z').to_pydatetime(),'age_minutes':1}):
            obs=anomalies.analyze_snapshot('X',snap,history,'iex',cal)
        self.assertTrue(obs['reference_warning']); self.assertEqual(anomalies.classify_anomaly(obs),[])
    def test_fundamental_risk(self):
        metrics={k:{'value':v} for k,v in {'revenue_growth_ttm_yoy_pct':10,'eps_growth_ttm_yoy_pct':10,'net_margin_ttm_pct':10,'operating_margin_ttm_pct':10,'pe_ttm':10,'total_debt_to_equity':6,'current_ratio':.8}.items()}
        f={'metrics':metrics,'sec_financials':{'annual_free_cash_flow_estimate':{'value_usd':-100}}}
        score,eligible,_,cautions=ranking.long_term(f,{},'Industrial',{'news':{'articles':[{'headline':'Merger-arb situation'}]}}); self.assertLess(score,45); self.assertFalse(eligible); self.assertTrue(any('cash flow' in s for s in cautions))
    def test_screen(self):
        self.assertIsNone(fundamental_screen.score({})); self.assertGreater(fundamental_screen.score({k:{'value':v} for k,v in {'net_margin_ttm_pct':5,'pe_ttm':15,'revenue_growth_ttm_yoy_pct':10}.items()}),0)
    def test_13f_xml(self):
        xml='<informationTable xmlns="urn:sec"><infoTable><nameOfIssuer>Example</nameOfIssuer><titleOfClass>COM</titleOfClass><cusip>123456789</cusip><shrsOrPrnAmt><sshPrnamt>100</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt></infoTable></informationTable>'
        old=institutional.holdings(xml); new=institutional.holdings(xml.replace('>100<','>150<')); self.assertEqual(institutional.compare(old,new)[0]['share_change'],50)
    def test_insider_window(self):
        row={'transactionCode':'P','transactionDate':'2025-01-01','filingDate':'2025-01-02','change':1,'transactionPrice':1}
        self.assertEqual(fundamentals.insider_summary({'data':[row]},'2026-11-24')['purchase_records'],0)
    def test_refresh_cooldown(self):
        with TemporaryDirectory() as tmp:
            data=Path(tmp); (data/'universe.json').touch()
            with patch.object(main,'DATA',data), patch.object(main,'read',side_effect=[{'generated_at':datetime.now(timezone.utc).isoformat(),'stocks':[{}],'additional_coverage_complete':False},{'universe':{'refresh_days':7,'incomplete_refresh_hours':24}}]):
                self.assertFalse(main.refresh_needed(False,False))

if __name__=='__main__': unittest.main()
