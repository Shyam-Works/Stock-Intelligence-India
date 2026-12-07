
import os
import json
import time
import requests
import pandas as pd

from pathlib import Path
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from dotenv import load_dotenv
from .scan_window import anchor

ROOT = Path(__file__).resolve().parents[1]

load_dotenv(ROOT / ".env")

DATA = ROOT / "data"
CACHE = ROOT / "cache"

DATA.mkdir(exist_ok=True)
CACHE.mkdir(exist_ok=True)

SETTINGS = json.loads(
    (ROOT / "config/settings.json").read_text()
)

CONFIG = SETTINGS["market_data"]

BASE_URL = "https://data.alpaca.markets"
PAPER_URL = "https://paper-api.alpaca.markets"

HEADERS = {
    "APCA-API-KEY-ID": os.getenv("ALPACA_API_KEY"),
    "APCA-API-SECRET-KEY": os.getenv("ALPACA_SECRET_KEY")
}

BATCH_SIZE = 50
BENCHMARK = "SPY"
NY = ZoneInfo("America/New_York")

session = requests.Session()
session.headers.update(HEADERS)


# --------------------------------------------------
# API requests with retry handling
# --------------------------------------------------

def get_json(url, params=None, retries=4):

    for attempt in range(retries):

        try:
            response = session.get(
                url,
                params=params,
                timeout=60
            )

            if response.status_code == 200:
                return response.json()

            if response.status_code == 429:
                wait = 30 * (attempt + 1)

                print(
                    f"Rate limit reached. "
                    f"Waiting {wait} seconds..."
                )

                time.sleep(wait)
                continue

            if response.status_code >= 500:
                time.sleep(5 * (attempt + 1))
                continue

            raise RuntimeError(
                f"Alpaca HTTP {response.status_code}"
            )

        except requests.RequestException:

            if attempt == retries - 1:
                raise RuntimeError(
                    "Market data request failed"
                ) from None

            time.sleep(5 * (attempt + 1))

    raise RuntimeError("API retry limit reached")


# --------------------------------------------------
# Load stock universe
# --------------------------------------------------

def load_universe():

    path = DATA / "universe.json"

    if not path.exists():
        raise FileNotFoundError(
            "Run python -m src.universe first."
        )

    universe = json.loads(
        path.read_text(encoding="utf-8")
    )

    symbols = {
        item["symbol"]
        for item in universe["stocks"]
    }

    symbols.add(BENCHMARK)

    return sorted(symbols)


# --------------------------------------------------
# Find latest completed market session
# --------------------------------------------------

def get_completed_session():

    now = anchor().astimezone(NY)

    calendar = get_json(
        f"{PAPER_URL}/v2/calendar",
        {
            "start": (
                now.date() - timedelta(days=15)
            ).isoformat(),
            "end": now.date().isoformat()
        }
    )

    completed = []

    for market_day in calendar:

        close_time = datetime.fromisoformat(
            f"{market_day['date']}T"
            f"{market_day['close']}"
        ).replace(tzinfo=NY)

        # Allow delayed SIP data to become available.
        if now >= close_time + timedelta(minutes=20):
            completed.append(market_day["date"])

    if not completed:
        raise RuntimeError(
            "No completed trading session found."
        )

    return max(completed)


# --------------------------------------------------
# Download one batch of historical stock prices
# --------------------------------------------------

def download_batch(symbols, start, end):

    params = {
        "symbols": ",".join(symbols),
        "timeframe": "1Day",
        "start": start,
        "end": end,
        "adjustment": "split",
        "feed": CONFIG["primary_feed"],
        "limit": 10000,
        "sort": "asc"
    }

    rows = []
    page_count = 0
    seen_tokens = set()

    while True:

        data = get_json(
            f"{BASE_URL}/v2/stocks/bars",
            params
        )

        page_count += 1

        for symbol, bars in (
            data.get("bars") or {}
        ).items():

            for bar in bars:

                rows.append({
                    "symbol": symbol,
                    "timestamp": bar.get("t"),
                    "open": bar.get("o"),
                    "high": bar.get("h"),
                    "low": bar.get("l"),
                    "close": bar.get("c"),
                    "volume": bar.get("v"),
                    "trade_count": bar.get("n"),
                    "vwap": bar.get("vw")
                })

        next_token = data.get("next_page_token")

        if not next_token:
            break

        if next_token in seen_tokens:
            raise RuntimeError(
                "Repeated pagination token"
            )

        seen_tokens.add(next_token)

        params["page_token"] = next_token

        time.sleep(0.4)

    return rows, page_count


# --------------------------------------------------
# Main historical data collection
# --------------------------------------------------

def normalize_bars(rows, completed_date):
    df = pd.DataFrame(rows, columns=["symbol", "timestamp", "open", "high", "low", "close", "volume", "trade_count", "vwap"])

    df["timestamp"] = pd.to_datetime(
        df["timestamp"],
        utc=True,
        errors="coerce"
    )

    df["date"] = (
        df["timestamp"]
        .dt.tz_convert(NY)
        .dt.strftime("%Y-%m-%d")
    )

    # Exclude unfinished daily candles.
    df = df[
        df["date"] <= completed_date
    ].copy()

    numeric_columns = [
        "open",
        "high",
        "low",
        "close",
        "volume",
        "trade_count",
        "vwap"
    ]

    for column in numeric_columns:
        df[column] = pd.to_numeric(
            df[column],
            errors="coerce"
        )

    df = df.dropna(
        subset=[
            "timestamp",
            "open",
            "high",
            "low",
            "close",
            "volume"
        ]
    )

    # Basic price and volume validation.
    df = df[
        (df["open"] > 0)
        & (df["close"] > 0)
        & (df["low"] > 0)
        & (df["volume"] >= 0)
        & (
            df["high"]
            >= df[["open", "close", "low"]].max(axis=1)
        )
        & (
            df["low"]
            <= df[["open", "close"]].min(axis=1)
        )
    ]

    df = (
        df.drop_duplicates(
            subset=["symbol", "date"],
            keep="last"
        )
        .sort_values(["symbol", "date"])
        .reset_index(drop=True)
    )

    return df


def collect_market_data():

    print("=" * 65)
    print("STOCK INTELLIGENCE - HISTORICAL MARKET DATA")
    print("=" * 65)

    symbols = load_universe()

    completed_date = get_completed_session()

    end_date = datetime.fromisoformat(
        completed_date
    ).date()

    start_date = end_date - timedelta(
        days=CONFIG["historical_days"]
    )

    now = anchor()

    end = min(
        now - timedelta(minutes=20),
        datetime.combine(
            end_date + timedelta(days=1),
            datetime.min.time(),
            tzinfo=NY
        ).astimezone(timezone.utc)
    )

    print(f"\nTotal requested symbols: {len(symbols)}")
    print(f"Benchmark: {BENCHMARK}")
    print(f"Historical start: {start_date}")
    print(f"Completed session: {completed_date}")
    print(f"Data feed: {CONFIG['primary_feed'].upper()}")
    print(f"Batch size: {BATCH_SIZE}")

    all_rows = []
    failed_batches = []

    batches = [
        symbols[i:i + BATCH_SIZE]
        for i in range(0, len(symbols), BATCH_SIZE)
    ]

    for index, batch in enumerate(batches, start=1):

        try:

            rows, pages = download_batch(
                batch,
                start_date.isoformat(),
                end.isoformat()
            )

            all_rows.extend(rows)

            returned_symbols = {
                row["symbol"] for row in rows
            }

            print(
                f"[{index}/{len(batches)}] "
                f"Requested: {len(batch)} | "
                f"Received: {len(returned_symbols)} | "
                f"Bars: {len(rows)} | "
                f"Pages: {pages}"
            )

        except RuntimeError as exc:

            failed_batches.append(batch)

            print(
                f"[WARNING] Batch {index}: {exc}"
            )

        time.sleep(0.5)

    if not all_rows:
        raise RuntimeError(
            "No historical market data downloaded"
        )

    df = normalize_bars(all_rows, completed_date)
    # Retry missing/stale symbols individually using the same anchored window.
    latest = df.groupby("symbol")["date"].max().to_dict()
    retry_symbols = sorted(symbol for symbol in symbols
                           if latest.get(symbol) != completed_date)
    retry_errors = {}
    retry_budget = int(CONFIG.get("individual_retry_budget", 25))
    if retry_budget < 0:
        raise RuntimeError("individual_retry_budget must be nonnegative")
    # Always prioritize the benchmark; systemic failures remain fatal in main.py.
    retry_symbols.sort(key=lambda symbol: (symbol != BENCHMARK, symbol))
    for symbol in retry_symbols[:retry_budget]:
        try:
            rows, _ = download_batch([symbol], start_date.isoformat(), end.isoformat())
            recovered = normalize_bars(rows, completed_date)
            recovered = recovered[recovered["symbol"] == symbol]
            if not recovered.empty:
                df = (pd.concat([df, recovered], ignore_index=True)
                      .drop_duplicates(["symbol", "date"], keep="last")
                      .sort_values(["symbol", "date"]).reset_index(drop=True))
            print(f"[RETRY] {symbol}: latest session {df.loc[df.symbol == symbol, 'date'].max()}")
        except RuntimeError as exc:
            if str(exc) in ("Alpaca HTTP 401", "Alpaca HTTP 403"):
                raise
            retry_errors[symbol] = str(exc)
            print(f"[WARNING] Individual retry {symbol}: {exc}")
        time.sleep(0.5)

    if df.empty:
        raise RuntimeError(
            "No valid historical bars after validation"
        )

    # ----------------------------------------------
    # Data quality checks
    # ----------------------------------------------

    counts = df.groupby("symbol").size()

    latest_dates = (
        df.groupby("symbol")["date"].max()
    )

    received_symbols = set(counts.index) & set(symbols)

    missing_symbols = sorted(
        set(symbols) - received_symbols
    )

    insufficient_history = sorted(
        counts[counts < 200].index.tolist()
    )

    stale_symbols = sorted(
        latest_dates[
            latest_dates < completed_date
        ].index.tolist()
    )

    ready_symbols = sorted(
        received_symbols
        - set(insufficient_history)
        - set(stale_symbols)
    )

    spy_dates = set(df.loc[df["symbol"] == BENCHMARK, "date"])
    internal_gap_counts = {}
    for symbol, group in df.groupby("symbol"):
        observed = set(group["date"])
        expected = {d for d in spy_dates if min(observed) <= d <= max(observed)}
        if expected - observed:
            internal_gap_counts[symbol] = len(expected - observed)

    quality = {
        "generated_at": datetime.now(
            timezone.utc
        ).isoformat(),
        "feed": CONFIG["primary_feed"],
        "adjustment": "split",
        "latest_completed_session": completed_date,
        "requested_symbols": len(symbols),
        "received_symbols": len(received_symbols),
        "total_daily_bars": len(df),
        "symbols_with_200_bars": int(
            (counts >= 200).sum()
        ),
        "ready_symbols": ready_symbols,
        "ready_symbol_count": len(ready_symbols),
        "missing_symbols": missing_symbols,
        "insufficient_history": insufficient_history,
        "stale_symbols": stale_symbols,
        "failed_batches": failed_batches,
        "individual_retry_symbols": retry_symbols[:retry_budget],
        "individual_retry_errors": retry_errors,
        "individual_retry_skipped": retry_symbols[retry_budget:],
        "ready_coverage_pct": round(100 * len(ready_symbols) / len(symbols), 4),
        "excluded_symbols": sorted(set(symbols) - set(ready_symbols)),
        "internal_gap_counts": internal_gap_counts,
        "benchmark_available": (
            BENCHMARK in ready_symbols
        )
    }

    # ----------------------------------------------
    # Save historical data
    # ----------------------------------------------

    # Only quality-approved symbols are available to downstream technical stages.
    analysis_df = df[df["symbol"].isin(ready_symbols)].copy()
    quality["published_daily_bars"] = len(analysis_df)
    analysis_df.to_csv(
        DATA / "historical_prices.csv.gz",
        index=False,
        compression="gzip"
    )

    (DATA / "market_data_quality.json").write_text(
        json.dumps(quality, indent=2),
        encoding="utf-8"
    )

    latest = (
        analysis_df.groupby("symbol")
        .tail(1)
        .reset_index(drop=True)
    )

    latest.to_csv(
        DATA / "latest_daily_prices.csv",
        index=False
    )

    print("\n" + "=" * 65)
    print("MARKET DATA QUALITY REPORT")
    print("=" * 65)

    print(f"Requested symbols: {len(symbols)}")
    print(f"Received symbols: {len(received_symbols)}")
    print(f"Total daily bars: {len(df):,}")
    print(f"Ready for analysis: {len(ready_symbols)}")
    print(f"Missing symbols: {len(missing_symbols)}")
    print(
        f"Insufficient history: "
        f"{len(insufficient_history)}"
    )
    print(f"Stale symbols: {len(stale_symbols)}")
    print(f"Failed batches: {len(failed_batches)}")
    print(
        f"SPY benchmark available: "
        f"{quality['benchmark_available']}"
    )

    if missing_symbols:
        print("\nMissing symbols:")
        print(", ".join(missing_symbols))

    if insufficient_history:
        print("\nSymbols with less than 200 daily bars:")
        print(", ".join(insufficient_history))

    if stale_symbols:
        print("\nSymbols with stale market data:")
        print(", ".join(stale_symbols))

    print("\nSaved: data/historical_prices.csv.gz")
    print("Saved: data/latest_daily_prices.csv")
    print("Saved: data/market_data_quality.json")

    return analysis_df, quality


if __name__ == "__main__":
    collect_market_data()
