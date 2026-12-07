
"""Offline contract test: synthetic intraday + company evidence through ranking/prompt/validation."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pandas as pd

from src import ranking, prompt_generator, validation
from test_rolling_window import START, END


class QualityIntegrationTests(unittest.TestCase):

    def test_pending_verification_pipeline(self):

        date = '2026-11-24'

        window = {
            'window_start': START.isoformat(),
            'window_end': END.isoformat()
        }

        t = (END - pd.Timedelta(minutes=30)).isoformat()

        q = {
            'status': 'AVAILABLE',
            'feed': 'yahoo',
            'age_minutes': 30,
            'latest_price': 102,
            'latest_bar_end': t,
            'latest_session': 'REGULAR',
            'momentum_30m_pct': .7,
            'momentum_60m_pct': 1.2,
            'dollar_volume_30m_estimate': 3000000,
            'dollar_volume_60m_estimate': 6000000,
            'rs_60m_pp': .5,
            'rolling_24h_pct': 5.1,
            'window_dollar_volume_estimate': 10000000,
            'bars': 40,
            'first_bar_start': (
                START + pd.Timedelta(minutes=10)
            ).isoformat()
        }

        row = {
            'symbol': 'X',
            'primary': q,
            'last_observed': q,
            'feeds': {
                'yahoo': q
            }
        }

        price = {
            'status': 'PENDING_CURRENT_SESSION',
            'previous_close_check': {
                'date': '2026-11-23',
                'status': 'SOURCE_AGREEMENT',
                'price_difference_pct': 0
            }
        }

        f = {
            'symbol': 'X',
            'metric_count': 5,
            'metric_status': 'AVAILABLE',
            'metrics': {
                k: {'value': v}
                for k, v in {
                    'net_margin_ttm_pct': 10,
                    'operating_margin_ttm_pct': 12,
                    'revenue_growth_ttm_yoy_pct': 8,
                    'eps_growth_ttm_yoy_pct': 10,
                    'pe_ttm': 20
                }.items()
            },
            'profile': {
                'name': 'Example Company',
                'industry': 'Software'
            }
        }

        o = {
            'symbol': 'X',
            'status': 'COMPLETED',
            'futures': {'contract': 'X FUT 2026-12-29', 'price_change_pct': 1.2, 'oi_change_pct': 6.5,
                        'buildup': 'LONG_BUILDUP', 'meaning': 'Price up with rising open interest'},
            'pcr_oi': 0.8,
            'max_call_oi_strike': {'strike': 110, 'open_interest': 5000},
            'max_put_oi_strike': {'strike': 95, 'open_interest': 4000},
            'unusual_volume_count': 1,
            'unusual_turnover_inr': 300000000,
            'unusual_volume_contracts': [{'contract': 'X 2026-12-29 110 CE', 'volume': 2000,
                                          'relative_volume': 12, 'turnover_inr': 300000000}]
        }

        meta = {
            'completed_market_session': date,
            'scan_complete': True,
            'candidate_count': 1,
            'processed_count': 1
        }

        files = {

            'universe.json': {
                'stocks': [
                    {
                        'symbol': 'X',
                        'name': 'Example Company'
                    }
                ],
                'additional_coverage_complete': False,
                'pending_profile_checks': 1
            },

            'market_data_quality.json': {
                'latest_completed_session': date,
                'requested_symbols': 2,
                'received_symbols': 2,
                'ready_symbols': ['X', 'NIFTYBEES'],
                'ready_symbol_count': 2,
                'missing_symbols': [],
                'insufficient_history': [],
                'stale_symbols': [],
                'failed_batches': [],
                'internal_gap_counts': {},
                'benchmark_available': True
            },

            'pattern_signals.json': {
                'summary': {
                    'market_session': date
                },
                'stocks': [
                    {
                        'symbol': 'X',
                        'date': date,
                        'close': 101,
                        'daily_change_pct': 1,
                        'signals': [
                            {
                                'category': 'MOVING_AVERAGE_BOUNCE',
                                'name': '20-day SMA bounce'
                            }
                        ]
                    }
                ]
            },

            'market_anomalies.json': {
                'all_observations': {
                    'X': {}
                },
                'nse_eod': {'X': {'date': date, 'close': 101, 'delivery_pct': 64.5, 'turnover_inr': 900000000}},
                'stocks': []
            },

            'intraday_intelligence.json': {
                **window,
                'coverage': {},
                'stocks': [row]
            },

            'options_intelligence.json': {
                **meta,
                **window,
                'historical_data_cutoff': (
                    END - pd.Timedelta(hours=1)
                ).isoformat(),
                'stocks': [o]
            },

            'company_intelligence.json': {
                **meta,
                **window,
                'stocks': [
                    {
                        'symbol': 'X',
                        'price_verification': price,
                        'news': {
                            'articles': []
                        }
                    }
                ]
            },

            'fundamental_intelligence.json': {
                **meta,
                'stocks': [f]
            },

            'institutional_intelligence.json': {
                'status': 'SAMPLED_AVAILABLE',
                'ticker_matches': {'X': [{'kind': 'BULK', 'date': '24-NOV-2026', 'side': 'BUY',
                                          'client': 'EXAMPLE FUND', 'quantity': 100000, 'price': 101,
                                          'value_inr': 10100000}]},
                'fii_dii': {'status': 'AVAILABLE', 'rows': [{'category': 'FII/FPI', 'date': '24-Nov-2026',
                                                             'net_value_inr_crore': -1250.5}]}
            }
        }

        with TemporaryDirectory() as tmp:

            data = Path(tmp)
            reports = data / 'reports'

            for name, value in files.items():
                (data / name).write_text(
                    json.dumps(value),
                    encoding='utf-8'
                )

            pd.DataFrame([
                {
                    'symbol': 'X',
                    'date': date,
                    'close': 101,
                    'sma_20': 100
                },
                {
                    'symbol': 'NIFTYBEES',
                    'date': date,
                    'close': 100,
                    'sma_20': 100
                }
            ]).to_csv(
                data / 'latest_indicators.csv',
                index=False
            )

            pd.DataFrame([
                {
                    'symbol': s,
                    'date': date,
                    'open': 100,
                    'high': 102,
                    'low': 99,
                    'close': 101,
                    'volume': 100000
                }
                for s in ['X', 'NIFTYBEES']
            ]).to_csv(
                data / 'historical_prices.csv.gz',
                index=False,
                compression='gzip'
            )

            with (
                patch.object(ranking, 'DATA', data),
                patch.object(prompt_generator, 'DATA', data),
                patch.object(prompt_generator, 'REPORTS', reports),
                patch.object(validation, 'DATA', data)
            ):

                ranking.run_ranking_engine()
                result = validation.run()
                prompt_generator.run_prompt_generator()

                text = (
                    reports / 'latest_prompt.txt'
                ).read_text(encoding='utf-8')

                self.assertIn(
                    'PENDING_CURRENT_SESSION', text
                )

                self.assertIn(
                    'Historical previous close only', text
                )

                self.assertIn('LONG_BUILDUP', text)
                self.assertIn('UNUSUAL_FNO_VOLUME', text)
                self.assertIn('delivery%=64.5', text)
                self.assertIn('BULK deal', text)
                self.assertIn('FII/FPI', text)
                self.assertIn('Indian equity analyst', text)
                self.assertIn('IST', text)
                self.assertNotIn('SPY', text)
                self.assertNotIn('SEC ', text)

                self.assertEqual(result['errors'], [])

                # Verify that eligible stocks enter rankings.
                ranked = json.loads(
                    (data / 'rankings.json').read_text(
                        encoding='utf-8'
                    )
                )

                self.assertIn(
                    'X',
                    {
                        item['symbol']
                        for item in ranked['all_stocks']
                    }
                )

                # Regression check:
                # Stale stocks must never enter rankings,
                # even when other evidence looks valid.
                quality = files['market_data_quality.json']

                quality['ready_symbols'] = ['NIFTYBEES']
                quality['ready_symbol_count'] = 1
                quality['stale_symbols'] = ['X']

                (data / 'market_data_quality.json').write_text(
                    json.dumps(quality),
                    encoding='utf-8'
                )

                ranking.run_ranking_engine()

                ranked = json.loads(
                    (data / 'rankings.json').read_text(
                        encoding='utf-8'
                    )
                )

                self.assertNotIn(
                    'X',
                    {
                        item['symbol']
                        for item in ranked['all_stocks']
                    }
                )

                for queue in ranked['rankings'].values():

                    self.assertNotIn(
                        'X',
                        {
                            item['symbol']
                            for item in queue
                        }
                    )


if __name__ == '__main__':
    unittest.main()
