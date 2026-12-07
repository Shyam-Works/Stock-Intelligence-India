import os
import unittest
from datetime import datetime,timezone,timedelta
from unittest.mock import patch
from src import intraday, ranking, intelligence, prompt_generator
from test_rolling_window import START,END,CAL,bar

class QualityTests(unittest.TestCase):
    def verification(self):
        return {'completed_date':'2026-11-24','previous_date':'2026-11-23','current_error':'HTTP 403','previous_error':None,'historical':{('X','2026-11-24'):105.,('X','2026-11-23'):100.},'current':{},'previous':{'X':{'c':100.}}}
    def test_current_denied_previous_agreement(self):
        with patch.dict(os.environ,{'SI_SCAN_AS_OF':END.isoformat()}):
            result=intelligence.verify_price('X',self.verification())
        self.assertEqual(result['status'],'PENDING_CURRENT_SESSION')
        self.assertEqual(result['previous_close_check']['status'],'SOURCE_AGREEMENT')
        self.assertFalse(result['live_price_verified']); self.assertIsNone(result['massive_close'])
    def test_both_denied_not_pending(self):
        v=self.verification();v.update(previous={},previous_error='HTTP 403')
        with patch.dict(os.environ,{'SI_SCAN_AS_OF':END.isoformat()}):
            result=intelligence.verify_price('X',v)
        self.assertEqual(result['status'],'UNAVAILABLE')
    def test_previous_mismatch_retained(self):
        v=self.verification();v['previous']['X']['c']=90.
        with patch.dict(os.environ,{'SI_SCAN_AS_OF':END.isoformat()}):
            result=intelligence.verify_price('X',v)
        self.assertEqual(result['previous_close_check']['status'],'PRICE_MISMATCH')
    def test_daily_agreement_is_not_live(self):
        v=self.verification(); v.update(current={'X':{'c':105.}},current_error=None)
        result=intelligence.verify_price('X',v)
        self.assertEqual(result['status'],'SOURCE_AGREEMENT');self.assertFalse(result['live_price_verified'])
    def test_bar_dollar_volume(self):
        t=datetime(2026,11,24,18,0,tzinfo=timezone.utc)
        q=intraday.summarize([bar(t+i*intraday.BAR,100,101,1000) for i in range(4)],START,END,END,'sip',CAL)
        self.assertEqual(q['dollar_volume_60m_estimate'],404000)
    def test_thin_bounce_blocked(self):
        q={'primary':{'feed':'sip','momentum_30m_pct':2.94,'momentum_15m_pct':2.94,'dollar_volume_30m_estimate':200,'latest_price':80}}
        self.assertTrue(ranking.current_swing({}, {}, q)[4])
    def test_sustained_liquid_momentum(self):
        q={'primary':{'feed':'sip','momentum_30m_pct':.8,'momentum_60m_pct':1.1,'dollar_volume_30m_estimate':200000,'dollar_volume_60m_estimate':400000,'rs_60m_pp':.6,'latest_price':100}}
        score,setup,_,_,blockers=ranking.current_swing({}, {}, q)
        self.assertTrue(setup);self.assertFalse(blockers);self.assertGreaterEqual(score,30)
    def test_afterhours_reversal_block(self):
        q={'primary':{'feed':'sip','latest_session':'AFTER_HOURS','latest_bar_end':END.isoformat(),'momentum_30m_pct':.8,'momentum_60m_pct':1.1,'dollar_volume_30m_estimate':200000,'dollar_volume_60m_estimate':400000,'rs_60m_pp':.6,'latest_price':93}}
        self.assertTrue(any('After-hours price' in x for x in ranking.current_swing({'date':'2026-11-24','close':100},{},q)[4]))
    def test_normal_closing_volume_not_alert(self):
        q={'status':'AVAILABLE','volume_last_hour_vs_previous_hour':9.85,'momentum_60m_pct':.1,'latest_bar_end':END.isoformat(),'latest_session':'REGULAR','dollar_volume_60m_estimate':10000000}
        self.assertEqual(ranking.intraday_events({'feeds':{'sip':q,'iex':q}}),(0,[]))
    def test_significant_window_move_retained(self):
        q={'status':'AVAILABLE','rolling_24h_pct':6,'latest_bar_end':END.isoformat(),'latest_session':'AFTER_HOURS','window_dollar_volume_estimate':1000000}
        score,events=ranking.intraday_events({'feeds':{'sip':q}});self.assertGreaterEqual(score,30);self.assertEqual(events[0]['type'],'WINDOW_MOVE')
    def test_option_timestamp_and_kind(self):
        t=(START+timedelta(hours=12)).isoformat(); o={'status':'COMPLETED','_cutoff':END.isoformat(),'large_transactions':[{'premium':1000000,'timestamp':t}]}
        _,events=ranking.anomaly({}, {},o,END,'2026-11-24',{},START,END)
        self.assertEqual(events[0]['timestamp'],t);self.assertEqual(events[0]['premium_kind'],'PRINT')
    def test_irrelevant_news_excluded(self):
        articles=[{'headline':'Leidos rises','url':'https://example.com/1','research_window':'LAST_24H'},{'headline':'Accenture earnings','url':'https://example.com/2','research_window':'BACKGROUND'}]
        catalog={}; refs=prompt_generator.select_news(articles,'ACN','Accenture',{},catalog)
        self.assertEqual(len(refs),1); self.assertEqual(catalog[refs[0]]['headline'],'Accenture earnings')

if __name__=='__main__': unittest.main()
