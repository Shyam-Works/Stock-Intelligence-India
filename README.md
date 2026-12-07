# Stock Intelligence — rolling 24-hour upgrade

Personal research scanner, not a trading system. Python 3.10+, Windows PowerShell instructions below. No paid API or OpenAI API added. Existing provider subscriptions, limits and terms still apply.

## Apply once

Extract the upgrade ZIP into a separate directory. From your existing project root, run the included `Apply-Upgrade.ps1` with `-ProjectRoot (Get-Location).Path`. It backs up source/config and copies only the upgrade files. It does not replace `.env`, `.venv`, `data`, `cache`, or `reports`. Stop any scan before installation. Do not publish API secrets or raw licensed data.

```powershell
python -m unittest discover -s tests -v
python main.py --reuse-universe
```

Dependencies are the same direct libraries already used (requests, pandas, numpy, python-dotenv, tzdata). If imports are missing: `python -m pip install -r requirements.txt`. Requirements are now UTF-8. The previous frozen list included unused packages; no need to uninstall them.

For subsequent runs use `python main.py`. The existing universe is reused until refresh is due; incomplete discovery refreshes at most once per 24 hours unless explicitly forced. `--reuse-universe` avoids universe API refresh; `--refresh-universe` forces it. Each run still checks the rest of the pipeline. If a run is interrupted, inspect `reports/scan_status.json` and the lock; never remove an active lock. The latest prompt remains from the prior successful run if a new run fails; check `prompt_is_new` and status before copying.

```powershell
Get-Content .\reports\latest_prompt.txt -Raw -Encoding UTF8 | Set-Clipboard
python dashboard.py
```

The dashboard runs only at http://127.0.0.1:8765. It starts the same main pipeline, polls actual stage status, shows a local log and copies a completed prompt. It is not a deployed web service. Do not expose this development server to the public internet. A scan can continue if the browser closes. If the dashboard itself exits, check the terminal/lock before starting a second run.

## Rolling window (new in this upgrade)

Each complete pipeline run fixes an immutable UTC anchor when `main.py` starts. The primary research period is the preceding 24 hours, including applicable extended-hours and overnight sessions, not the previous calendar day. Daily history still supplies moving averages, long-term context and historical verification. The Massive timezone and dashboard failed-stage hotfixes are included; do not apply them separately afterward.

- `src/scan_window.py` shares the trigger across modules; `src/intraday.py` requests completed 15-minute Alpaca SIP, BOATS and IEX bars for the stock universe plus SPY, retains feed coverage and errors, and reports timestamps, observed movement, 15m/30m/1h/4h momentum, and last-hour versus preceding-hour volume when contiguous same-session bars exist. SIP/BOATS use a 20-minute conservative cutoff. IEX is limited-venue, not consolidated real-time pricing. A closed market may have no recent bars. No 24-hour return is fabricated when the baseline is missing; same-feed approximate returns use observed endpoints, not interpolated prices.
- `src/options.py` selects new candidates from rolling-window observations plus separate fundamental context and limits sampled transaction history to the fixed 24-hour start and delayed cutoff. Historical daily option volume remains context. `src/intelligence.py` labels news `LAST_24H` or `BACKGROUND`; later-published articles are excluded. SEC filings and financial metrics are retrospective background and may be collected after the trigger.
- `src/ranking.py` no longer awards unusual-activity points to completed daily gains. Swing selection requires recent bullish intraday evidence. Price mismatches remain blockers. If Massive cannot verify the latest completed day, its status is explicitly unavailable; research leads may still be shown, but external verification is required before any entry. `src/validation.py` checks shared event windows. `src/prompt_generator.py` shows timestamps and coverage, with older history labelled separately.
- This is bar-based screening, not full tick-by-tick market coverage. The preceding-hour volume ratio is not a historical same-clock RVOL baseline. Options/news/fundamentals remain shortlist-based; the scanner does not inspect every possible event or contract. The free API's entitlement for every intraday feed requires live validation. Thresholds remain experimental, not a guarantee of returns.

`data/intraday_intelligence.json` contains per-symbol feed evidence. The dashboard now displays the run window, a separate intraday stage and correct failed-stage labels. A regular scan refreshes market evidence regardless of whether the universe list is reused. Use `--refresh-universe` only when expanding/updating membership, not to obtain current prices.

## New and changed files

- `src/universe.py`: cache checkpoints after each request, negative caching, never-seen-first rotation, cooldown and retention of last known eligible market cap with age/status. Discovery remains incomplete until enough budgeted scans; non-USD/unavailable profiles need additional verification.
- `src/market_data.py`, `src/anomalies.py`: benchmark-relative missing-session diagnostics, calendar-aware session labels, all-symbol quote retention, explicit reference warnings, bounded BOATS hourly corroboration. Same-provider corroboration is not independent overnight validation; delayed/venue-limited snapshots remain unverified.
- `src/options.py`: conservative identical-fingerprint exclusion and counts; small contract batches to reduce symbol-order pagination bias; independent fundamental candidate slots; current quote reference when available. Genuine identical prints may be undercounted. No assertion of trade direction, opening/closing, buyer identity or net flow; still sampled. No full-market option sweep.
- `src/fundamental_screen.py`: rotating 40-profile budget, cached for 14 days, reserves up to six independent financial discovery slots. Full universe coverage accumulates across scans, not one run. The financial score is a coarse screen, not a valuation model.
- `src/fundamentals.py`, `src/ranking.py`: stale/mismatched balance-sheet facts excluded from current fields, insider date window, leverage, negative FCF, valuation and possible corporate-event risk. Corporate-event headlines are unverified leads. Sector-specific assessment still required. Technical weights are experimental.
- `src/institutional.py`: sample three configured SEC managers (CIKs 1067983, 1037389, 1350694), compare two consecutive original 13F-HR filings by CUSIP/share class, exclude amended periods instead of incorrectly merging them. Explicit mapping in `config/settings.json` is required for confirmed ticker association. Exact issuer-name-only matches are tentative, not verified. Do not interpret share count changes as current buys or sells. No all-manager coverage.
- `src/validation.py`: cross-file consistency and OHLCV checks, warnings and fail-closed validation.
- `src/backtesting.py`: exploratory technical-only next-open test of two rules on up to 100 current-universe stocks, 5/10/30/90 trading-day horizons, 20 bps assumed round-trip cost. Current membership and survivorship bias, no delisting/dividend adjustment or out-of-sample validation. Not a backtest of the full scanner.
- `src/performance.py`: forward research ledger deduped by stock/category/signal session. Conservative next session after actual recording; price returns, benchmark, adverse excursion and cost assumption. A newly recorded historical signal is not retroactively entered. Long horizons mature over time; delisted/unavailable observations remain unresolved.
- `src/prompt_generator.py`: one compact self-contained prompt, warnings, quote ages, options duplicates, sampled 13F and SPY context. Historical records remain local.
- `main.py`: progress state, full pipeline, output freshness checks, credential preflight and previous report preservation. No automatic resume after critical errors; rerun after resolving failure.

## Outputs

`reports/latest_prompt.txt`, `reports/scan_status.json`, `data/validation.json`, `data/fundamental_screen.json`, `data/institutional_intelligence.json`, `data/backtest_summary.json`, `data/backtest_observations.csv`, `data/performance_ledger.json`.

## Verification performed when building this package

For this rolling-window upgrade: Python compile and 19 targeted unit tests (the previous ten plus nine new rolling-window checks). Live API and full end-to-end validation remain necessary. Earlier backend tests and exploratory backtests are not tests of the new intraday strategy. No live API credentials were used. A COMPLETED_WITH_WARNINGS result is expected with incomplete universe coverage and sampled data; read warnings.

## Deployment boundary

For cloud deployment, use an authenticated trigger (not public unauthenticated GitHub dispatch), a worker such as GitHub Actions, durable cache/ledger/report storage (e.g. Supabase), and a thin Vercel UI polling persisted stage status. Do not put the API keys or GitHub token in browser code. Do not commit `.env`, raw data, backups, cache or reports. Verify free-tier quotas and provider redistribution terms. GitHub/Supabase/Vercel provisioning, secrets, access control, concurrency and persistence are not part of this local package.

## Data quality update (2026-11-24)

This package builds on the Rolling 24h Upgrade. Install with `Apply-Upgrade.ps1`; existing settings, credentials, data, reports, and cache remain intact. The previous standalone hotfixes are already incorporated. Stop the dashboard and any scans before applying.

Changes:
- If the current completed session returns HTTP 403, the same Eastern date is being scanned, and the preceding grouped request succeeds, label current verification `PENDING_CURRENT_SESSION`. Record the explicitly dated previous-close comparison separately. If both requests fail, keep `UNAVAILABLE`. Neither historical comparison verifies live quotes. A previous-close mismatch blocks swing/long-term promotion until investigated.
- Keep the exact anchored 24-hour research window, existing maximum 45-minute recent-bar age, and existing SIP/BOATS delays. Preserve the latest available bar even if stale and an eligible timestamped snapshot within the anchor as context. Do not treat snapshots as contiguous bars. Report recent vs any-window coverage separately. A newer sampled trade materially below the bar blocks swing promotion, pending verification.
- Provisional swing research gate: contiguous 30-minute and 60-minute gains of at least 0.4%, estimated traded values of at least USD 100,000 and USD 250,000 respectively, plus historical setup, relative strength, or volume support. A same-session after-hours decline of at least 3% from the regular close blocks swing promotion. These are uncalibrated thresholds, not trading rules or proven predictive signals. Shorter/less liquid moves remain raw data and may be missed by shortlist research.
- Unusual price moves: 5% for full/partial window or segment peaks, 2%/2.5%/3%/4% for 15m/30m/60m/240m, estimated traded value of at least USD 100,000. Existing overnight snapshot threshold retained, as unverified evidence. Volume acceleration requires SIP, at least 3x previous hour, positive 1h change of at least 1%, and estimated USD 250,000 traded in the latest hour. Volume alone does not make a high-priority alert. Queue gate: anomaly score >=30 or sampled gross option event >=USD 500,000; options direction is unknown. Actual alert count requires live measurement. No historical same-clock volume baseline is implemented.
- Additional enrichment slots favour strong current price/volume leads before historical candidates. Independent fundamental screening still reserves initial slots and rotates a budgeted cache. Whole-universe profile coverage requires subsequent scans.
- Preserve option event timestamps and print/cluster distinction, remove redundant feed summaries and unverified issuer-name matches from the prompt. Direct company mentions in headlines/summaries are preferred; unmatched news remains in raw data. 13F CUSIP mappings remain unconfigured. No live institutional buying claims.
- Offline test suite: 32 passing tests (including one synthetic ranking-validation-prompt integration fixture). Earlier cooldown test now uses an independent temporary directory rather than requiring existing universe data. No live API test or full 567-stock replay was performed for this patch; the latest uploaded text lacks raw intraday bars needed to compute traded value. Actual prompt size and alert counts will vary. No change to API subscription requirements.

After installation:

```powershell
python -m unittest discover -s tests -v
python -u main.py --refresh-universe 2>&1 | Tee-Object -FilePath .\reports\full_scan.log
```

The refresh checks additional company profiles; the older market-wide grouped date is solely universe eligibility context, never the rolling opportunity window. Thereafter use `python -u main.py` for automatic universe refresh cooldown, or `--reuse-universe` for a faster scan. Check `reports/scan_status.json`, `reports/latest_prompt.txt` and `reports/full_scan.log`. Run `python dashboard.py` for the local UI after validation. A pending same-day cross-check is an honest data limitation, not a fatal pipeline failure. Verify current quotes before any trading decisions.
