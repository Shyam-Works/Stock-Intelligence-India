import os
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
from src import intraday, ranking, intelligence, prompt_generator
from test_rolling_window import START, END, CAL, bar


class QualityTests(unittest.TestCase):
    def verification(self):
        return {'completed_date': '2026-11-24', 'previous_date': '2026-11-23', 'current_error': 'HTTP 404', 'previous_error': None,
                'historical': {('X', '2026-11-24'): 105., ('X', '2026-11-23'): 100.}, 'current': {}, 'previous': {'X': {'c': 100.}}}

    def test_bhavcopy_not_yet_published_is_pending(self):
        with patch.dict(os.environ, {'SI_SCAN_AS_OF': END.isoformat()}):
            result = intelligence.verify_price('X', self.verification())
        self.assertEqual(result['status'], 'PENDING_CURRENT_SESSION')
        self.assertEqual(result['previous_close_check']['status'], 'SOURCE_AGREEMENT')
        self.assertFalse(result['live_price_verified'])
        self.assertIsNone(result['nse_close'])

    def test_both_missing_not_pending(self):
        v = self.verification(); v.update(previous={}, previous_error='HTTP 404')
        with patch.dict(os.environ, {'SI_SCAN_AS_OF': END.isoformat()}):
            self.assertEqual(intelligence.verify_price('X', v)['status'], 'UNAVAILABLE')

    def test_previous_mismatch_retained(self):
        v = self.verification(); v['previous']['X']['c'] = 90.
        with patch.dict(os.environ, {'SI_SCAN_AS_OF': END.isoformat()}):
            self.assertEqual(intelligence.verify_price('X', v)['previous_close_check']['status'], 'PRICE_MISMATCH')

    def test_daily_agreement_is_not_live(self):
        v = self.verification(); v.update(current={'X': {'c': 105.}}, current_error=None)
        result = intelligence.verify_price('X', v)
        self.assertEqual(result['status'], 'SOURCE_AGREEMENT'); self.assertFalse(result['live_price_verified'])

    def test_split_shows_as_mismatch(self):
        v = self.verification(); v.update(current={'X': {'c': 52.5}}, current_error=None)
        self.assertEqual(intelligence.verify_price('X', v)['status'], 'PRICE_MISMATCH')

    def test_bar_turnover(self):
        t = datetime(2026, 11, 24, 4, 0, tzinfo=timezone.utc)
        q = intraday.summarize([bar(t + i * intraday.BAR, 100, 101, 1000) for i in range(4)], START, END, END, 'yahoo', CAL)
        self.assertEqual(q['dollar_volume_60m_estimate'], 404000)

    def test_thin_bounce_blocked(self):
        q = {'primary': {'feed': 'yahoo', 'momentum_30m_pct': 2.94, 'momentum_15m_pct': 2.94, 'dollar_volume_30m_estimate': 200, 'latest_price': 80}}
        self.assertTrue(ranking.current_swing({}, {}, q)[4])

    def test_sustained_liquid_momentum(self):
        q = {'primary': {'feed': 'yahoo', 'momentum_30m_pct': .8, 'momentum_60m_pct': 1.1, 'dollar_volume_30m_estimate': 3e6, 'dollar_volume_60m_estimate': 6e6, 'rs_60m_pp': .6, 'latest_price': 100}}
        score, setup, _, penalties, blockers = ranking.current_swing({}, {}, q)
        self.assertTrue(setup); self.assertFalse(blockers); self.assertGreaterEqual(score, 30)
        self.assertTrue(any('Yahoo' in p for p in penalties))

    def test_below_inr_turnover_floor_blocked(self):
        q = {'primary': {'feed': 'yahoo', 'momentum_30m_pct': .8, 'momentum_60m_pct': 1.1, 'dollar_volume_30m_estimate': 3e5, 'dollar_volume_60m_estimate': 6e5, 'rs_60m_pp': .6, 'latest_price': 100}}
        self.assertTrue(ranking.current_swing({}, {}, q)[4])

    def test_extended_above_sma20_blocked(self):
        q = {'primary': {'feed': 'yahoo', 'momentum_30m_pct': .8, 'momentum_60m_pct': 1.1, 'dollar_volume_30m_estimate': 3e6, 'dollar_volume_60m_estimate': 6e6, 'rs_60m_pp': .6, 'latest_price': 120}}
        self.assertTrue(any('extended' in b for b in ranking.current_swing({}, {'sma_20': 100}, q)[4]))

    def test_normal_closing_volume_not_alert(self):
        q = {'status': 'AVAILABLE', 'volume_last_hour_vs_previous_hour': 9.85, 'momentum_60m_pct': .1, 'latest_bar_end': END.isoformat(), 'latest_session': 'REGULAR', 'dollar_volume_60m_estimate': 1e8}
        self.assertEqual(ranking.intraday_events({'feeds': {'yahoo': q}}), (0, []))

    def test_significant_window_move_retained(self):
        q = {'status': 'AVAILABLE', 'rolling_24h_pct': 6, 'latest_bar_end': END.isoformat(), 'latest_session': 'REGULAR', 'window_dollar_volume_estimate': 1e8}
        score, events = ranking.intraday_events({'feeds': {'yahoo': q}})
        self.assertGreaterEqual(score, 30); self.assertEqual(events[0]['type'], 'WINDOW_MOVE')

    def test_fno_event_timestamp_and_kind(self):
        t = (START + timedelta(hours=12)).isoformat()
        o = {'status': 'COMPLETED', '_cutoff': t, 'unusual_volume_count': 3, 'unusual_turnover_inr': 3e8}
        _, events = ranking.anomaly({}, {}, o, END, '2026-11-24', {}, START, END)
        self.assertEqual(events[0]['timestamp'], t)
        self.assertEqual(events[0]['type'], 'UNUSUAL_FNO_VOLUME'); self.assertEqual(events[0]['points'], 20)

    def test_small_fno_turnover_ignored(self):
        o = {'status': 'COMPLETED', '_cutoff': (START + timedelta(hours=12)).isoformat(), 'unusual_volume_count': 1, 'unusual_turnover_inr': 1e6}
        self.assertEqual(ranking.anomaly({}, {}, o, END, '2026-11-24', {}, START, END), (0, []))

    def test_irrelevant_news_excluded(self):
        articles = [{'headline': 'Infosys shares rise', 'url': 'https://example.com/1', 'research_window': 'LAST_24H'},
                    {'headline': 'TCS Q3 results beat estimates', 'url': 'https://example.com/2', 'research_window': 'BACKGROUND'}]
        catalog = {}; refs = prompt_generator.select_news(articles, 'TCS', 'Tata Consultancy Services Ltd.', {}, catalog)
        self.assertEqual(len(refs), 1); self.assertEqual(catalog[refs[0]]['headline'], 'TCS Q3 results beat estimates')

    def test_indian_catalyst_keywords(self):
        self.assertIn('CAPITAL_ACTIVITY', intelligence.classify_news('Board approves bonus issue and buyback', ''))
        self.assertIn('REGULATORY', intelligence.classify_news('SEBI issues order', ''))


if __name__ == '__main__':
    unittest.main()
