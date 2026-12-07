import os
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
from src import intraday, ranking, intelligence
from src.scan_window import window

UTC = timezone.utc
END = datetime(2026, 11, 24, 11, 0, tzinfo=UTC)  # Tuesday 16:30 IST, after NSE close
START = END - timedelta(hours=24)
CAL = None  # NSE sessions come from weekday hours + configured holidays


def bar(t, o=100, c=101, v=100):
    return {'t': t.isoformat(), 'o': o, 'c': c, 'h': max(o, c) + .1, 'l': min(o, c) - .1, 'v': v}


class RollingWindowTests(unittest.TestCase):
    def test_anchor(self):
        with patch.dict(os.environ, {'SI_SCAN_AS_OF': END.isoformat()}):
            self.assertEqual(window(), (START, END))

    def test_old_and_partial_bars_excluded(self):
        prev_session = datetime(2026, 11, 23, 9, 45, tzinfo=UTC)  # Monday 15:15 IST, ends at close
        rows = [bar(prev_session, c=140), bar(datetime(2026, 11, 24, 9, 30, tzinfo=UTC)),
                bar(datetime(2026, 11, 24, 9, 45, tzinfo=UTC), c=150)]
        cutoff = datetime(2026, 11, 24, 9, 50, tzinfo=UTC)  # last bar not complete yet
        q = intraday.summarize(rows, START, END, cutoff, 'yahoo', CAL)
        self.assertEqual(q['bars'], 1)
        self.assertEqual(q['latest_price'], 101)
        self.assertAlmostEqual(q['rolling_24h_pct'], (101 / 140 - 1) * 100, places=3)
        self.assertEqual(q['first_observed_move_pct'], 1)

    def test_volume_contiguity(self):
        first = datetime(2026, 11, 24, 4, 0, tzinfo=UTC)  # 09:30 IST
        rows = [bar(first + i * intraday.BAR, 100 + i, 101 + i, 100 if i < 4 else 200) for i in range(8)]
        q = intraday.summarize(rows, START, END, END, 'yahoo', CAL)
        self.assertEqual(q['volume_last_hour_vs_previous_hour'], 2)
        self.assertAlmostEqual(q['momentum_60m_pct'], (108 / 104 - 1) * 100, places=3)
        q2 = intraday.summarize(rows[:3] + rows[4:], START, END, END, 'yahoo', CAL)
        self.assertNotIn('volume_last_hour_vs_previous_hour', q2)

    def test_no_closed_session_bars(self):
        sat = datetime(2026, 11, 28, 6, 0, tzinfo=UTC)
        q = intraday.summarize([bar(sat - timedelta(minutes=20))], sat - timedelta(hours=24), sat, sat, 'yahoo', CAL)
        self.assertEqual(q['status'], 'NO_BARS_IN_WINDOW')

    def test_pre_open_and_after_close_bars_ignored(self):
        rows = [bar(datetime(2026, 11, 24, 3, 30, tzinfo=UTC)), bar(datetime(2026, 11, 24, 10, 15, tzinfo=UTC))]
        self.assertEqual(intraday.summarize(rows, START, END, END, 'yahoo', CAL)['status'], 'NO_BARS_IN_WINDOW')

    def test_closing_bar_current_after_close(self):
        from src.india import bar_freshness
        close_bar = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)  # Tue 15:30 IST
        self.assertEqual(bar_freshness(close_bar, datetime(2026, 11, 24, 17, 40, tzinfo=UTC)), 'LAST_SESSION_CLOSE')  # 23:10 IST
        self.assertEqual(bar_freshness(close_bar, datetime(2026, 11, 25, 3, 0, tzinfo=UTC)), 'LAST_SESSION_CLOSE')    # Wed 08:30 IST
        self.assertEqual(bar_freshness(close_bar, datetime(2026, 11, 25, 4, 0, tzinfo=UTC)), 'STALE')                 # Wed 09:30 IST
        self.assertEqual(bar_freshness(datetime(2026, 11, 24, 7, 0, tzinfo=UTC), datetime(2026, 11, 24, 17, 40, tzinfo=UTC)), 'STALE')  # midday bar
        friday = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)
        self.assertEqual(bar_freshness(friday, datetime(2026, 11, 29, 12, 0, tzinfo=UTC)), 'LAST_SESSION_CLOSE')  # Sunday

    def test_choose_after_close(self):
        q = {'status': 'AVAILABLE', 'age_minutes': 430, 'latest_price': 100, 'latest_bar_end': datetime(2026, 11, 24, 10, 0, tzinfo=UTC).isoformat()}
        self.assertEqual(intraday.choose({'yahoo': q}, datetime(2026, 11, 24, 17, 10, tzinfo=UTC))['freshness'], 'LAST_SESSION_CLOSE')
        self.assertEqual(intraday.choose({'yahoo': q}, datetime(2026, 11, 25, 5, 0, tzinfo=UTC)), {})

    def test_missing_or_stale_cannot_qualify(self):
        q = {'status': 'AVAILABLE', 'age_minutes': 46, 'latest_price': 100}
        self.assertEqual(intraday.choose({'yahoo': q}), {})
        _, _, _, _, blockers = ranking.current_swing({'daily_change_pct': 25, 'signals': [{'category': 'BREAKOUT', 'name': 'Breakout'}]}, {}, {})
        self.assertTrue(blockers)

    def test_completed_daily_gain_not_scored(self):
        score, events = ranking.anomaly({'daily_change_pct': 25, 'relative_volume': 5}, {}, {}, END, '2026-11-23', {}, START, END)
        self.assertEqual((score, events), (0, []))

    def test_old_fno_activity_not_scored(self):
        o = {'status': 'COMPLETED', '_cutoff': (START - timedelta(seconds=1)).isoformat(), 'unusual_volume_count': 2, 'unusual_turnover_inr': 6e8}
        self.assertEqual(ranking.anomaly({}, {}, o, END, '2026-11-23', {}, START, END), (0, []))
        o['_cutoff'] = (START + timedelta(hours=1)).isoformat()
        self.assertGreater(ranking.anomaly({}, {}, o, END, '2026-11-23', {}, START, END)[0], 0)

    def test_news_window(self):
        with patch.dict(os.environ, {'SI_SCAN_AS_OF': END.isoformat()}):
            rows = intelligence.mark_news_window([{'published_at': (START - timedelta(seconds=1)).isoformat()}, {'published_at': START.isoformat()}, {'published_at': (END + timedelta(seconds=1)).isoformat()}])
            self.assertEqual([r['research_window'] for r in rows], ['BACKGROUND', 'LAST_24H'])

    def test_incomplete_feed_not_used(self):
        q = intraday.summarize([bar(datetime(2026, 11, 24, 9, 0, tzinfo=UTC))], START, END, END, 'yahoo', CAL, False)
        self.assertEqual(q['status'], 'INCOMPLETE_FEED')
        self.assertEqual(ranking.intraday_events({'feeds': {'yahoo': q}}), (0, []))


if __name__ == '__main__':
    unittest.main()
