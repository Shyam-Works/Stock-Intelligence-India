import io
import unittest
import zipfile
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pandas as pd

from src import anomalies, fundamental_screen, fundamentals, india, intelligence, options, ranking
import main

UTC = timezone.utc

SEC_BHAV = """SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER
RELIANCE, EQ, 24-Nov-2026, 1500.00, 1505.00, 1530.00, 1498.00, 1525.00, 1526.10, 1517.20, 1000000, 15172.00, 50000, 620000, 62.00
RELIANCE, BL, 24-Nov-2026, 1500.00, 1510.00, 1510.00, 1510.00, 1510.00, 1510.00, 1510.00, 5000, 75.50, 1, -, -
ABCX, BE, 24-Nov-2026, 50.00, 50.00, 52.50, 50.00, 52.50, 52.50, 51.00, 1000, 0.51, 10, 1000, 100.00
"""

FO_COLUMNS = ['TradDt', 'BizDt', 'Sgmt', 'Src', 'FinInstrmTp', 'FinInstrmId', 'ISIN', 'TckrSymb', 'SctySrs', 'XpryDt', 'FininstrmActlXpryDt',
              'StrkPric', 'OptnTp', 'FinInstrmNm', 'OpnPric', 'HghPric', 'LwPric', 'ClsPric', 'LastPric', 'PrvsClsgPric', 'UndrlygPric',
              'SttlmPric', 'OpnIntrst', 'ChngInOpnIntrst', 'TtlTradgVol', 'TtlTrfVal', 'TtlNbOfTxsExctd', 'SsnId', 'NewBrdLotQty']


def fo_row(sym, kind, opt, strike, close, prev, oi, doi, vol, turnover, expiry='2026-12-29', tp='STO'):
    if opt == 'FUT':
        tp = 'STF'
    return ['2026-11-24', '2026-11-24', 'FO', 'NSE', tp, 1, '', sym, '', expiry, expiry, strike if opt != 'FUT' else '', '' if opt == 'FUT' else opt,
            'x', close, close, close, close, close, prev, 1500, close, oi, doi, vol, turnover, 10, 'F1', 250]


def fo_zip(rows):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('fo.csv', pd.DataFrame(rows, columns=FO_COLUMNS).to_csv(index=False))
    return buf.getvalue()


class IndiaSourceTests(unittest.TestCase):
    def test_session_classification(self):
        self.assertEqual(india.classify_session(pd.Timestamp('2026-11-24T04:00:00Z')), 'REGULAR')     # 09:30 IST
        self.assertEqual(india.classify_session(pd.Timestamp('2026-11-24T03:35:00Z')), 'PRE_OPEN')    # 09:05 IST
        self.assertEqual(india.classify_session(pd.Timestamp('2026-11-24T10:30:00Z')), 'CLOSED_OR_UNKNOWN')  # 16:00 IST
        self.assertEqual(india.classify_session(pd.Timestamp('2026-11-28T05:00:00Z')), 'CLOSED_OR_UNKNOWN')  # Saturday

    def test_configured_holiday_closed(self):
        with patch.object(india, 'HOLIDAYS', {'2026-11-24'}):
            self.assertEqual(india.classify_session(pd.Timestamp('2026-11-24T05:00:00Z')), 'CLOSED_OR_UNKNOWN')

    def test_completed_session_waits_for_close(self):
        dates = ['2026-11-23', '2026-11-24']
        self.assertEqual(india.completed_session(dates, datetime(2026, 11, 24, 14, 0, tzinfo=india.IST)), '2026-11-23')
        self.assertEqual(india.completed_session(dates, datetime(2026, 11, 24, 16, 5, tzinfo=india.IST)), '2026-11-24')

    def test_yahoo_symbols(self):
        self.assertEqual(india.yahoo('M&M'), 'M&M.NS')
        self.assertEqual(india.from_yahoo('BAJAJ-AUTO.NS'), 'BAJAJ-AUTO')

    def test_security_bhavcopy(self):
        df = india.parse_security_bhavcopy(SEC_BHAV)
        self.assertEqual(df.loc['RELIANCE', 'series'], 'EQ')
        self.assertAlmostEqual(df.loc['RELIANCE', 'close'], 1526.10)
        self.assertAlmostEqual(df.loc['RELIANCE', 'delivery_pct'], 62.0)
        self.assertAlmostEqual(df.loc['RELIANCE', 'turnover_inr'], 15172 * 1e5)
        self.assertIn('ABCX', df.index)

    def test_fo_bhavcopy(self):
        df = india.parse_udiff_fo(fo_zip([fo_row('RELIANCE', 'STO', 'CE', 1600, 20, 15, 1000, 100, 500, 1e7),
                                          fo_row('RELIANCE', 'STF', 'FUT', None, 1530, 1505, 9000, 500, 800, 3e9),
                                          fo_row('NIFTY', 'IDO', 'PE', 24000, 50, 60, 10, 1, 5, 1e5, tp='IDO')]))
        self.assertEqual(list(df['contract_type']), ['CE', 'FUT', 'PE'])
        self.assertEqual(list(df['is_index']), [False, False, True])
        self.assertEqual(df.iloc[0]['expiry'], '2026-12-29')

    def test_deals(self):
        text = 'Date,Symbol,Security Name,Client Name,Buy/Sell,Quantity Traded,Trade Price / Wght. Avg. Price,Remarks\n24-NOV-2026,ABC,ABC Ltd,XYZ FUND,BUY,"1,00,000",250.5,-\n'
        rows = india.parse_deals(text, 'BULK')
        self.assertEqual(rows[0]['side'], 'BUY'); self.assertEqual(rows[0]['quantity'], 100000); self.assertEqual(rows[0]['value_inr'], 25050000)

    def test_rss(self):
        xml = ('<rss><channel><item><title>Reliance Q2 profit rises - Mint</title><link>https://example.com/a</link>'
               '<pubDate>Tue, 24 Nov 2026 06:00:00 GMT</pubDate><source url="https://livemint.com">Mint</source></item></channel></rss>')
        rows = intelligence.parse_rss(xml)
        self.assertEqual(rows[0]['headline'], 'Reliance Q2 profit rises'); self.assertEqual(rows[0]['source'], 'Mint')
        self.assertEqual(rows[0]['published_at'], '2026-11-24T06:00:00+00:00')


class BackendTests(unittest.TestCase):
    def test_reference_close_excludes_same_day(self):
        history = pd.DataFrame([{'date': '2026-11-23', 'close': 100}, {'date': '2026-11-24', 'close': 105}])
        self.assertEqual(anomalies.get_reference_close(history, pd.Timestamp('2026-11-24T05:00:00Z')), (100.0, '2026-11-23'))

    def test_snapshot_alert(self):
        history = pd.DataFrame([{'date': '2026-11-23', 'close': 100}])
        bars = pd.DataFrame([{'timestamp': '2026-11-24T05:00:00Z', 'close': 110}, {'timestamp': '2026-11-24T05:15:00Z', 'close': 111}])
        end = datetime(2026, 11, 24, 5, 40, tzinfo=UTC)
        obs = anomalies.analyze_snapshot('X', bars, history, end)  # second bar ends 05:30, inside the delay -> excluded
        self.assertEqual(obs['price'], 110); self.assertEqual(obs['market_session'], 'REGULAR')
        self.assertEqual(anomalies.classify_anomaly(obs)[0]['severity'], 'EXCEPTIONAL')

    def test_delivery_alert(self):
        alert = anomalies.analyze_delivery('X', {'delivery_pct': 70, 'date': '2026-11-24'}, {'return_1d_pct': 2, 'relative_volume_20': 2})
        self.assertEqual(alert['type'], 'HIGH_DELIVERY_BUYING')
        self.assertIsNone(anomalies.analyze_delivery('X', {'delivery_pct': 30}, {'return_1d_pct': 2, 'relative_volume_20': 2}))

    def test_fundamental_risk(self):
        metrics = {k: {'value': v} for k, v in {'revenue_growth_ttm_yoy_pct': 10, 'eps_growth_ttm_yoy_pct': 10, 'net_margin_ttm_pct': 10, 'operating_margin_ttm_pct': 10, 'pe_ttm': 10, 'total_debt_to_equity': 6, 'current_ratio': .8}.items()}
        f = {'metrics': metrics, 'financials': {'annual_free_cash_flow_estimate': {'value': -100}}}
        score, eligible, _, cautions = ranking.long_term(f, {}, 'Capital Goods', {'news': {'articles': [{'headline': 'Open offer: take private bid'}]}})
        self.assertLess(score, 45); self.assertFalse(eligible); self.assertTrue(any('cash flow' in s for s in cautions))

    def test_nbfc_needs_special_assessment(self):
        metrics = {k: {'value': 10} for k in ('revenue_growth_ttm_yoy_pct', 'eps_growth_ttm_yoy_pct', 'net_margin_ttm_pct', 'operating_margin_ttm_pct', 'pe_ttm')}
        self.assertFalse(ranking.long_term({'metrics': metrics}, {}, 'Finance - NBFC')[1])

    def test_yahoo_metric_units(self):
        m = fundamentals.extract_metrics({'revenueGrowth': .12, 'debtToEquity': 45.0, 'profitMargins': .1, 'freeCashflow': 1e9, 'sharesOutstanding': 1e8, 'trailingPE': 25})
        self.assertEqual(m['revenue_growth_ttm_yoy_pct']['value'], 12); self.assertEqual(m['total_debt_to_equity']['value'], .45)
        self.assertEqual(m['free_cash_flow_per_share_ttm']['value'], 10); self.assertIsNone(m['beta'])

    def test_screen(self):
        self.assertIsNone(fundamental_screen.score({}))
        self.assertGreater(fundamental_screen.score({k: {'value': v} for k, v in {'net_margin_ttm_pct': 5, 'pe_ttm': 15, 'revenue_growth_ttm_yoy_pct': 10}.items()}), 0)

    def test_insider_window(self):
        rows = [{'acqName': 'Promoter A', 'tdpTransactionType': 'Buy', 'acqfromDt': '01-Jan-2025', 'intimDt': '03-Jan-2025', 'secAcq': '100', 'secVal': '1000'},
                {'acqName': 'Promoter A', 'tdpTransactionType': 'Buy', 'acqfromDt': '10-Nov-2026', 'intimDt': '12-Nov-2026', 'secAcq': '100', 'secVal': '250000'},
                {'acqName': 'Director B', 'tdpTransactionType': 'Sell', 'acqfromDt': '11-Nov-2026', 'intimDt': '12-Nov-2026', 'secAcq': '10', 'secVal': '5000'}]
        rows.append({'acqName': 'Director C', 'tdpTransactionType': 'Buy', 'acqfromDt': '13-Nov-2026', 'intimDt': '14-Nov-2026 18:30:12', 'secAcq': '5', 'secVal': '100'})
        rows.append({'acqName': 'X', 'tdpTransactionType': 'Pledge Creation', 'acqfromDt': '13-Nov-2026', 'intimDt': '14-Nov-2026'})
        s = fundamentals.insider_summary({'data': rows}, '2026-11-24')
        self.assertEqual((s['purchase_records'], s['sale_records']), (2, 1)); self.assertEqual(s['purchase_value_estimate'], 250100)
        self.assertEqual(s['skipped_reasons'], {'outside_90d': 1, 'type:PLEDGE CREATION': 1}); self.assertIn('acqName', s['sample_raw_record'])

    def test_insider_pledges_and_latest_disclosure(self):
        rows = [{'acqName': 'Promoter', 'acqMode': 'Market Purchase', 'acqfromDt': '07-Aug-2024', 'intimDt': '08-Aug-2024', 'secAcq': '1', 'secVal': '1'},
                {'acqName': 'Promoter', 'acqMode': 'Pledge Revoke', 'acqfromDt': '01-Nov-2026', 'intimDt': '03-Nov-2026'},
                {'acqName': 'Promoter', 'acqMode': 'Pledge', 'acqfromDt': '05-Nov-2026', 'intimDt': '06-Nov-2026'}]
        s = fundamentals.insider_summary({'data': rows}, '2026-11-24')
        self.assertEqual((s['purchase_records'], s['sale_records']), (0, 0))
        self.assertEqual(s['latest_disclosure_date'], '2026-11-06')
        self.assertEqual(s['pledge_events_90d'], {'REVOKE': 1, 'CREATE': 1})

    def test_filled_symbol_checked_against_last_bar(self):
        v = {'completed_date': '2026-11-24', 'previous_date': '2026-11-23', 'current_error': None, 'previous_error': None,
             'historical': {('X', '2026-11-24'): 100., ('X', '2026-11-23'): 99.}, 'current': {'X': {'c': 100.}}, 'previous': {'X': {'c': 99.}},
             'nse_filled': {'X'}, 'intraday_close': {'X': 100.4}}
        r = intelligence.verify_price('X', v)
        self.assertEqual(r['status'], 'SOURCE_AGREEMENT'); self.assertIn('15-minute', r['method'])
        v['intraday_close'] = {}
        self.assertEqual(intelligence.verify_price('X', v)['status'], 'UNAVAILABLE')

    def test_insider_retry_and_shape(self):
        row = {'acqName': 'Promoter A', 'tdpTransactionType': 'Buy', 'acqfromDt': '10-Nov-2026', 'intimDt': '12-Nov-2026', 'secAcq': '100', 'secVal': '250000'}
        class Fake:
            calls = []
            def get(self, path, params=None):
                self.calls.append(params)
                return {'data': []} if 'from_date' in params else {'data': [row], 'acqNameList': []}
        fake = Fake()
        with patch.object(fundamentals, 'nse', return_value=fake):
            out = fundamentals.insider_trades('ABC', '2026-11-24')
        self.assertEqual(len(fake.calls), 2); self.assertEqual(out['purchase_records'], 1)
        self.assertEqual(out['response_shape'][0], 'dict:data')

    def test_buildup(self):
        self.assertEqual(options.buildup(2, 100), 'LONG_BUILDUP')
        self.assertEqual(options.buildup(2, -100), 'SHORT_COVERING')
        self.assertEqual(options.buildup(-2, 100), 'SHORT_BUILDUP')
        self.assertEqual(options.buildup(-2, -100), 'LONG_UNWINDING')

    def test_fo_stock_analysis(self):
        def book(day, call_vol):
            return india.parse_udiff_fo(fo_zip([
                fo_row('ABC', 'STF', 'FUT', None, 1530, 1500, 11000, 1000, 800, 3e9),
                fo_row('ABC', 'STO', 'CE', 1600, 20, 15, 5000, 2000, call_vol, call_vol * 2e4),
                fo_row('ABC', 'STO', 'CE', 1700, 5, 4, 2000, 0, 50, 1e5),
                fo_row('ABC', 'STO', 'PE', 1400, 10, 12, 3000, 500, 100, 2e5)]))
        books = {'2026-11-20': book('2026-11-20', 100), '2026-11-21': book('2026-11-21', 100), '2026-11-24': book('2026-11-24', 2000)}
        out = options.analyze_stock({'symbol': 'ABC', 'reasons': [], 'fno_eligible': True}, '2026-11-24', books)
        self.assertEqual(out['status'], 'COMPLETED')
        self.assertEqual(out['futures']['buildup'], 'LONG_BUILDUP')
        self.assertEqual(out['max_call_oi_strike']['strike'], 1600); self.assertEqual(out['max_put_oi_strike']['strike'], 1400)
        self.assertEqual(out['pcr_oi'], round(3000 / 7000, 3))
        self.assertEqual(out['unusual_volume_count'], 1); self.assertEqual(out['unusual_volume_contracts'][0]['relative_volume'], 20)

    def test_non_fno_stock(self):
        self.assertEqual(options.analyze_stock({'symbol': 'XYZ', 'reasons': [], 'fno_eligible': False}, '2026-11-24', {})['status'], 'NOT_FNO')

    def test_refresh_cooldown(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp); (data / 'universe.json').touch()
            with patch.object(main, 'DATA', data), patch.object(main, 'read', side_effect=[{'generated_at': datetime.now(UTC).isoformat(), 'stocks': [{}], 'additional_coverage_complete': False}, {'universe': {'refresh_days': 7, 'incomplete_refresh_hours': 24}}]):
                self.assertFalse(main.refresh_needed(False, False))


if __name__ == '__main__':
    unittest.main()
