# Stock Intelligence India

A personal research scanner for Indian stocks (NSE). It checks the **NIFTY 500** every run and finds stocks with:

- **Swing setups**: a historical chart setup (breakout, moving-average bounce, channel support) plus confirmed momentum in the last 24 hours.
- **Unusual activity**: sharp price or volume moves, or F&O contracts trading far above normal.
- **Long-term quality**: profitable, growing companies that pass a basic financial screen.

It then writes a **ChatGPT research prompt**. Paste the prompt into ChatGPT with web search on. ChatGPT verifies live prices, news and exchange filings, then says which ideas, if any, are worth buying. If nothing qualifies, it tells you to wait.

> The scanner finds research leads. It does not predict prices or place orders. Scores are untested priorities, not probabilities. This is not investment advice. Check the live NSE price, your position size and your stop-loss before any trade.

No API keys or paid subscriptions are needed.

## Run it in GitHub (no install)

1. Open the repo on GitHub, then go to **Actions → Stock Intelligence India scan → Run workflow**. Tick **refresh_universe** on the first run.
2. Wait about 15–25 minutes, then open the run.
3. The **Summary** page shows the ChatGPT prompt in a box. Copy it and paste it into ChatGPT with web search on. The same prompt is also in the downloadable `stock-intelligence-results` artifact.

No secrets are needed for this. The stock list and the performance ledger are kept between runs using the GitHub Actions cache. If you later add the `SUPABASE_URL` and `SUPABASE_SECRET_KEY` secrets, runs are also saved for the Vercel dashboard.

## Quick start on your PC (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt

python check_sources.py          # confirms Yahoo / NSE are reachable from your PC
python -m unittest discover -s tests

python main.py --refresh-universe   # first run: downloads the NIFTY 500 and F&O lists
python main.py                       # later runs
Get-Content .\reports\latest_prompt.txt -Raw -Encoding UTF8 | Set-Clipboard
```

To get the button version, run `python dashboard.py`. It opens a local page at http://127.0.0.1:8765 with Run, progress and Copy-prompt buttons.

**When to run:** after about **4:00 PM IST** on a trading day. Yahoo then has the full day of 15-minute bars, and NSE has usually published its end-of-day files: bhavcopy, delivery % and F&O. A run during market hours also works. In that case the delivery and F&O data come from the previous session, and the NSE price check shows `PENDING_CURRENT_SESSION`.

A full run takes about 10–20 minutes. Most of the time goes to downloading 500 stocks' history from Yahoo.

## Data sources

| What | Source | Notes |
|---|---|---|
| Stock list | NIFTY 500 constituents CSV (niftyindices.com, NSE archive fallback) | Filtered by price ≥ ₹20 and daily turnover ≥ ₹5 crore (`config/settings.json`) |
| Daily prices (400 days) | Yahoo Finance via `yfinance` (`.NS` symbols) | Split-adjusted, not dividend-adjusted |
| 15-minute bars (last 24 h) | Yahoo Finance | Unofficial and possibly delayed. The ranking penalises this and the prompt asks ChatGPT to verify |
| Independent price check, delivery % | NSE `sec_bhavdata_full` bhavcopy (UDiFF CM fallback) | Official end-of-day file, published in the evening |
| F&O | NSE UDiFF F&O bhavcopy, last 6 sessions | Futures build-up, PCR, call/put OI walls, contracts with unusual volume. End-of-day only; India publishes no option trade prints |
| News | Google News (India edition) RSS + Yahoo Finance headlines | Headlines are leads, not confirmed catalysts |
| Exchange filings, insider trades (SEBI PIT), board meetings, FII/DII | NSE website API | **Optional.** NSE often blocks cloud servers. The scan continues and labels them `UNAVAILABLE` |
| Bulk / block deals | NSE archive `bulk.csv`, `block.csv` | Latest published day, matched by exact NSE symbol |
| Fundamentals | Yahoo Finance company data | P/E, growth, margins, ROE, debt/equity, FCF, promoter/insider holding |

The benchmark is **NIFTYBEES**, the NIFTY 50 ETF. It is used for relative strength and for the session calendar. Holidays are detected from the data itself. To label holiday sessions explicitly, add dates to `market.nse_holidays` in `config/settings.json`.

## Pipeline

`main.py` runs these stages in order and checks every output before the next stage starts:

`universe → market_data → indicators → patterns → anomalies (Yahoo 15-min bars + NSE delivery) → intraday → fundamental_screen → options (F&O) → intelligence (news, filings, price check) → fundamentals → institutional (deals, FII/DII) → ranking → validation → backtesting → performance → prompt_generator`

Outputs:
- `reports/latest_prompt.txt` (the ChatGPT prompt)
- `reports/scan_status.json`
- `data/rankings.json`
- `data/*.json` (all raw evidence)

A failed run never presents an old prompt as new. Check `prompt_is_new` in the status file.

## Tuning (`config/settings.json`)

- `universe.index_file`: switch to `ind_nifty200list.csv` or `ind_nifty100list.csv` for a smaller, faster, more liquid universe.
- `inr_thresholds`: minimum ₹ turnover for a 30-minute or 60-minute move, and for unusual F&O turnover. This stops thin moves in small stocks from qualifying.
- `scanner.high_delivery_percent`: delivery % that counts as "high" on an up-day (default 60).
- `backtesting.transaction_cost_bps`: assumed round-trip cost (default 30 bps ≈ STT + brokerage + stamp duty).

## Cloud version (GitHub Actions + Supabase + Vercel)

1. In the GitHub repo, add the secrets `SUPABASE_URL` and `SUPABASE_SECRET_KEY`. Use the same Supabase setup as the US version: table `public.scan_runs` and a **private** bucket `stock-intelligence`.
2. The workflow `.github/workflows/stock-intelligence.yml` runs the tests and then `python -m src.cloud_runner`. Start it from the Actions tab or from the web dashboard. To run it automatically every weekday at 16:45 IST, uncomment the `schedule` block.
3. Deploy `web/` to Vercel as described in `web/README.md`. The dashboard dispatches the workflow in `Shyam-Works/stock-intelligence-india`. You can override this with the `GITHUB_OWNER` and `GITHUB_REPO` env vars.

The first time, run `python check_sources.py` inside the workflow as well, by adding a step. That shows which NSE sources GitHub's servers can reach.

## Known limitations

- Yahoo Finance is unofficial. It can rate-limit, lag or miss bars. A missing bar is not zero activity.
- NSE's website API often refuses cloud IPs. The scan still completes without announcements, insider trades and FII/DII data, but the prompt has less evidence. The archive files (bhavcopy, F&O, deals) are more reliable.
- F&O analysis is end-of-day. Open-interest changes do not show who bought or sold.
- The ranking weights and thresholds come from the US version, adapted to ₹ and Indian valuation levels. They are not validated. The built-in backtest is technical-only, uses today's NIFTY 500 (survivorship bias), and is not evidence of future returns.
- Upper/lower circuit, ASM/GSM surveillance and F&O ban status are not checked by the scanner. The prompt asks ChatGPT to check them.
