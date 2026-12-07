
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
            'feed': 'sip',
            'age_minutes': 30,
            'latest_price': 102,
            'latest_bar_end': t,
            'latest_session': 'AFTER_HOURS',
            'momentum_30m_pct': .7,
            'momentum_60m_pct': 1.2,
            'dollar_volume_30m_estimate': 200000,
            'dollar_volume_60m_estimate': 400000,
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
                'sip': q,
                'boats': {
                    'status': 'NO_BARS_IN_WINDOW'
                },
                'iex': {
                    'status': 'NO_BARS_IN_WINDOW'
                }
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
            'large_transactions': [
                {
                    'premium': 600000,
                    'timestamp': (
                        END - pd.Timedelta(hours=2)
                    ).isoformat(),
                    'type': 'call'
                }
            ]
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
                'ready_symbols': ['X', 'SPY'],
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
                    END - pd.Timedelta(minutes=20)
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
                'ticker_matches': {},
                'tentative_ticker_matches': {
                    'X': [
                        {
                            'manager': 'Do not attribute'
                        }
                    ]
                }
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
                    'symbol': 'SPY',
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
                for s in ['X', 'SPY']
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

                self.assertIn('kind=PRINT', text)

                self.assertNotIn(
                    'Do not attribute', text
                )

                self.assertEqual(result['errors'], [])

                self.assertIn(
                    'No verified CUSIP-to-ticker mappings',
                    text
                )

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

                quality['ready_symbols'] = ['SPY']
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
