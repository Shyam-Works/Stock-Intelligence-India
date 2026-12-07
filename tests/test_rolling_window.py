import os
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
from src import intraday, ranking, options, intelligence
from src.scan_window import window

UTC=timezone.utc
END=datetime(2026,11,24,22,5,tzinfo=UTC) # 5:05 PM Eastern
START=END-timedelta(hours=24)
CAL={'2026-11-23':{'open':'09:30','close':'16:00'}, '2026-11-24':{'open':'09:30','close':'16:00'}}

def bar(t,o=100,c=101,v=100):
    return {'t':t.isoformat(),'o':o,'c':c,'h':max(o,c)+.1,'l':min(o,c)-.1,'v':v}

class RollingWindowTests(unittest.TestCase):
    def test_anchor(self):
        with patch.dict(os.environ,{'SI_SCAN_AS_OF':END.isoformat()}):
            self.assertEqual(window(),(START,END))
    def test_old_and_partial_bars_excluded(self):
        rows=[bar(START-timedelta(hours=2),c=140),bar(END-timedelta(minutes=35)),bar(END-timedelta(minutes=5),c=150)]
        q=intraday.summarize(rows,START,END,END-timedelta(minutes=20),'sip',CAL)
        self.assertEqual(q['bars'],1); self.assertEqual(q['latest_price'],101)
        self.assertIsNone(q['rolling_24h_pct']); self.assertEqual(q['first_observed_move_pct'],1)
    def test_volume_contiguity(self):
        first=datetime(2026,11,24,18,0,tzinfo=UTC)
        rows=[bar(first+i*intraday.BAR,100+i,101+i,100 if i<4 else 200) for i in range(8)]
        q=intraday.summarize(rows,START,END,END,'sip',CAL)
        self.assertEqual(q['volume_last_hour_vs_previous_hour'],2)
        self.assertAlmostEqual(q['momentum_60m_pct'],(108/104-1)*100,places=3)
        q2=intraday.summarize(rows[:3]+rows[4:],START,END,END,'sip',CAL)
        self.assertNotIn('volume_last_hour_vs_previous_hour',q2)
    def test_no_closed_session_bars(self):
        friday=datetime(2026,11,27,20,0,tzinfo=UTC)
        sat=friday+timedelta(days=1)
        q=intraday.summarize([bar(sat-timedelta(minutes=20))],sat-timedelta(hours=24),sat,sat,'sip',{'2026-11-27':{'open':'09:30','close':'13:00'}})
        self.assertEqual(q['status'],'NO_BARS_IN_WINDOW')
    def test_missing_or_stale_cannot_qualify(self):
        q={'status':'AVAILABLE','age_minutes':46,'latest_price':100}
        self.assertEqual(intraday.choose({'sip':q}),{})
        _,_,_,_,blockers=ranking.current_swing({'daily_change_pct':25,'signals':[{'category':'BREAKOUT','name':'Breakout'}]}, {}, {})
        self.assertTrue(blockers)
    def test_completed_daily_gain_not_scored(self):
        score,events=ranking.anomaly({'daily_change_pct':25,'relative_volume':5},{},{},END,'2026-11-23',{},START,END)
        self.assertEqual((score,events),(0,[]))
    def test_old_option_prints_not_scored(self):
        o={'status':'COMPLETED','_cutoff':(END-timedelta(minutes=20)).isoformat(),'large_transactions':[{'premium':1000000,'timestamp':(START-timedelta(seconds=1)).isoformat()}]}
        self.assertEqual(ranking.anomaly({}, {},o,END,'2026-11-23',{},START,END),(0,[]))
        o['large_transactions'][0]['timestamp']=(START+timedelta(hours=1)).isoformat()
        self.assertGreater(ranking.anomaly({}, {},o,END,'2026-11-23',{},START,END)[0],0)
    def test_news_window(self):
        with patch.dict(os.environ,{'SI_SCAN_AS_OF':END.isoformat()}):
            rows=intelligence.mark_news_window([{'published_at':(START-timedelta(seconds=1)).isoformat()},{'published_at':START.isoformat()},{'published_at':(END+timedelta(seconds=1)).isoformat()}])
            self.assertEqual([r['research_window'] for r in rows],['BACKGROUND','LAST_24H'])
    def test_incomplete_feed_not_used(self):
        q=intraday.summarize([bar(END-timedelta(minutes=20))],START,END,END,'iex',CAL,False)
        self.assertEqual(q['status'],'INCOMPLETE_FEED')
        self.assertEqual(ranking.intraday_events({'feeds':{'iex':q}}),(0,[]))

if __name__=='__main__': unittest.main()
