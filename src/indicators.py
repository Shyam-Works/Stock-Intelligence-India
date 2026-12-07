
import json
import numpy as np
import pandas as pd

from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

from .india import BENCHMARK  # NIFTY 50 ETF (NIFTYBEES)

# --------------------------------------------------
# Mathematical helper functions
# --------------------------------------------------

def safe_divide(numerator, denominator):
    return numerator / denominator.replace(0, np.nan)


def wilder(series, period=14):

    result = pd.Series(
        np.nan,
        index=series.index,
        dtype=float
    )

    values = series.dropna()

    if len(values) < period:
        return result

    previous = values.iloc[:period].mean()

    result.loc[values.index[period - 1]] = previous

    for index, value in values.iloc[period:].items():

        previous = (
            previous * (period - 1) + value
        ) / period

        result.loc[index] = previous

    return result


# --------------------------------------------------
# Calculate indicators for one stock
# --------------------------------------------------

def calculate_indicators(stock):

    df = (
        stock.sort_values("date")
        .copy()
        .reset_index(drop=True)
    )

    close = df["close"]
    high = df["high"]
    low = df["low"]
    volume = df["volume"]

    previous_close = close.shift(1)

    # ----------------------------------------------
    # 1. Moving averages
    # ----------------------------------------------

    for period in [20, 50, 100, 200]:

        name = f"sma_{period}"

        df[name] = close.rolling(
            period,
            min_periods=period
        ).mean()

        df[f"distance_sma_{period}_pct"] = (
            safe_divide(close, df[name]) - 1
        ) * 100

        df[f"sma_{period}_slope_5d_pct"] = (
            df[name].pct_change(5, fill_method=None)
            * 100
        )

    for period in [9, 12, 21, 26]:

        df[f"ema_{period}"] = close.ewm(
            span=period,
            adjust=False,
            min_periods=period
        ).mean()

    # ----------------------------------------------
    # 2. Price returns and gaps
    # ----------------------------------------------

    for period in [1, 5, 10, 20, 60, 120, 252]:

        df[f"return_{period}d_pct"] = (
            close.pct_change(period, fill_method=None)
            * 100
        )

    df["opening_gap_pct"] = (
        safe_divide(
            df["open"],
            previous_close
        ) - 1
    ) * 100

    df["intraday_change_pct"] = (
        safe_divide(close, df["open"]) - 1
    ) * 100

    # ----------------------------------------------
    # 3. RSI
    # ----------------------------------------------

    delta = close.diff()

    gains = delta.clip(lower=0)
    losses = -delta.clip(upper=0)

    avg_gain = wilder(gains, 14)
    avg_loss = wilder(losses, 14)

    rs = safe_divide(avg_gain, avg_loss)

    rsi = 100 - (100 / (1 + rs))

    rsi = rsi.mask(
        (avg_loss == 0) & (avg_gain > 0),
        100
    )

    rsi = rsi.mask(
        (avg_gain == 0) & (avg_loss == 0),
        50
    )

    df["rsi_14"] = rsi

    # ----------------------------------------------
    # 4. MACD
    # ----------------------------------------------

    df["macd"] = df["ema_12"] - df["ema_26"]

    df["macd_signal"] = df["macd"].ewm(
        span=9,
        adjust=False,
        min_periods=9
    ).mean()

    df["macd_histogram"] = (
        df["macd"] - df["macd_signal"]
    )

    # ----------------------------------------------
    # 5. Average True Range
    # ----------------------------------------------

    true_range = pd.concat(
        [
            high - low,
            (high - previous_close).abs(),
            (low - previous_close).abs()
        ],
        axis=1
    ).max(axis=1)

    df["atr_14"] = wilder(true_range, 14)

    df["atr_pct"] = (
        safe_divide(df["atr_14"], close) * 100
    )

    # ----------------------------------------------
    # 6. Volume intelligence
    # ----------------------------------------------

    df["average_volume_20"] = (
        volume.shift(1).rolling(20).mean()
    )

    df["average_volume_50"] = (
        volume.shift(1).rolling(50).mean()
    )

    df["relative_volume_20"] = safe_divide(
        volume,
        df["average_volume_20"]
    )

    df["relative_volume_50"] = safe_divide(
        volume,
        df["average_volume_50"]
    )

    df["dollar_volume"] = close * volume

    df["average_dollar_volume_20"] = (
        df["dollar_volume"]
        .shift(1)
        .rolling(20)
        .mean()
    )

    df["volume_zscore_20"] = safe_divide(
        volume - df["average_volume_20"],
        volume.shift(1).rolling(20).std(ddof=0)
    )

    # ----------------------------------------------
    # 7. On Balance Volume
    # ----------------------------------------------

    direction = np.sign(close.diff()).fillna(0)

    df["obv"] = (direction * volume).cumsum()

    df["obv_change_20"] = df["obv"].diff(20)

    df["obv_pressure_20"] = safe_divide(
        df["obv_change_20"],
        volume.rolling(20).sum()
    )

    # ----------------------------------------------
    # 8. Chaikin Money Flow
    # ----------------------------------------------

    multiplier = safe_divide(
        (close - low) - (high - close),
        high - low
    ).fillna(0)

    money_flow_volume = multiplier * volume

    df["cmf_20"] = safe_divide(
        money_flow_volume.rolling(20).sum(),
        volume.rolling(20).sum()
    )

    df["accumulation_distribution"] = (
        money_flow_volume.cumsum()
    )

    df["ad_line_pressure_20"] = safe_divide(
        df["accumulation_distribution"].diff(20),
        volume.rolling(20).sum()
    )

    # ----------------------------------------------
    # 9. Money Flow Index
    # ----------------------------------------------

    typical_price = (high + low + close) / 3

    raw_money_flow = typical_price * volume

    price_direction = typical_price.diff()

    positive_flow = raw_money_flow.where(
        price_direction > 0,
        0
    )

    negative_flow = raw_money_flow.where(
        price_direction < 0,
        0
    )

    positive_flow.iloc[0] = np.nan
    negative_flow.iloc[0] = np.nan

    positive_sum = positive_flow.rolling(14).sum()
    negative_sum = negative_flow.rolling(14).sum()

    money_ratio = safe_divide(
        positive_sum,
        negative_sum
    )

    mfi = 100 - (100 / (1 + money_ratio))

    mfi = mfi.mask(
        (negative_sum == 0) & (positive_sum > 0),
        100
    )

    mfi = mfi.mask(
        (negative_sum == 0) & (positive_sum == 0),
        50
    )

    df["mfi_14"] = mfi

    # ----------------------------------------------
    # 10. ADX and directional movement
    # ----------------------------------------------

    up_move = high.diff()
    down_move = -low.diff()

    plus_dm = pd.Series(
        np.where(
            (up_move > down_move) & (up_move > 0),
            up_move,
            0.0
        ),
        index=df.index
    )

    minus_dm = pd.Series(
        np.where(
            (down_move > up_move) & (down_move > 0),
            down_move,
            0.0
        ),
        index=df.index
    )

    plus_dm.iloc[0] = np.nan
    minus_dm.iloc[0] = np.nan

    directional_atr = wilder(
        true_range.where(previous_close.notna()),
        14
    )

    df["plus_di"] = (
        100 * safe_divide(
            wilder(plus_dm, 14),
            directional_atr
        )
    )

    df["minus_di"] = (
        100 * safe_divide(
            wilder(minus_dm, 14),
            directional_atr
        )
    )

    dx = 100 * safe_divide(
        (df["plus_di"] - df["minus_di"]).abs(),
        df["plus_di"] + df["minus_di"]
    )

    dx = dx.mask(
        (df["plus_di"] == 0)
        & (df["minus_di"] == 0),
        0
    )

    df["adx_14"] = wilder(dx, 14)

    # ----------------------------------------------
    # 11. Bollinger Bands
    # ----------------------------------------------

    middle = close.rolling(20).mean()
    std = close.rolling(20).std(ddof=0)

    df["bb_middle"] = middle
    df["bb_upper"] = middle + 2 * std
    df["bb_lower"] = middle - 2 * std

    df["bb_width_pct"] = (
        safe_divide(
            df["bb_upper"] - df["bb_lower"],
            middle
        ) * 100
    )

    df["bb_percent_b"] = safe_divide(
        close - df["bb_lower"],
        df["bb_upper"] - df["bb_lower"]
    )

    df["bb_width_percentile_120"] = (
        df["bb_width_pct"]
        .rolling(120, min_periods=60)
        .rank(pct=True)
        * 100
    )

    # ----------------------------------------------
    # 12. Historical support and resistance
    # ----------------------------------------------

    # Today's candle is deliberately excluded.

    for period in [20, 50, 100, 252]:

        df[f"prior_high_{period}"] = (
            high.shift(1).rolling(period).max()
        )

        df[f"prior_low_{period}"] = (
            low.shift(1).rolling(period).min()
        )

        df[f"distance_high_{period}_pct"] = (
            safe_divide(
                close,
                df[f"prior_high_{period}"]
            ) - 1
        ) * 100

        df[f"distance_low_{period}_pct"] = (
            safe_divide(
                close,
                df[f"prior_low_{period}"]
            ) - 1
        ) * 100

    # ----------------------------------------------
    # 13. Daily VWAP position
    # ----------------------------------------------

    df["distance_vwap_pct"] = (
        safe_divide(close, df["vwap"]) - 1
    ) * 100

    # ----------------------------------------------
    # 14. Historical volatility
    # ----------------------------------------------

    log_return = np.log(
        safe_divide(close, previous_close)
    )

    df["volatility_20_annualized_pct"] = (
        log_return.rolling(20).std()
        * np.sqrt(252)
        * 100
    )

    df["history_bars"] = np.arange(
        1,
        len(df) + 1
    )

    return df


# --------------------------------------------------
# Relative strength against the NIFTY 50 benchmark
# --------------------------------------------------

def add_relative_strength(df):

    benchmark = (
        df[df["symbol"] == BENCHMARK]
        [["date", "close"]]
        .rename(columns={"close": "spy_close"})
    )

    if benchmark.empty:
        raise RuntimeError(f"{BENCHMARK} benchmark is missing")

    df = df.merge(
        benchmark,
        on="date",
        how="left",
        validate="many_to_one"
    )

    df = (
        df.sort_values(["symbol", "date"])
        .reset_index(drop=True)
    )

    df["relative_strength_ratio"] = safe_divide(
        df["close"],
        df["spy_close"]
    )

    for period in [5, 20, 60, 120]:

        df[f"relative_strength_{period}d_pct"] = (
            df.groupby("symbol")[
                "relative_strength_ratio"
            ].pct_change(period, fill_method=None)
            * 100
        )

    return df


# --------------------------------------------------
# Main indicator engine
# --------------------------------------------------

def run_indicator_engine():

    print("=" * 65)
    print("STOCK INTELLIGENCE - TECHNICAL INDICATORS")
    print("=" * 65)

    input_file = DATA / "historical_prices.csv.gz"

    if not input_file.exists():
        raise FileNotFoundError(
            "Run python -m src.market_data first."
        )

    quality = json.loads(
        (DATA / "market_data_quality.json")
        .read_text(encoding="utf-8")
    )

    completed_session = quality[
        "latest_completed_session"
    ]

    prices = pd.read_csv(input_file)

    prices["date"] = prices["date"].astype(str)

    prices = prices[
        prices["date"] <= completed_session
    ].copy()

    prices = prices.drop_duplicates(
        subset=["symbol", "date"]
    )

    groups = list(prices.groupby("symbol"))

    print(f"\nHistorical records: {len(prices):,}")
    print(f"Symbols: {len(groups)}")
    print(f"Market session: {completed_session}")

    calculated = []

    for index, (symbol, group) in enumerate(
        groups,
        start=1
    ):

        result = calculate_indicators(group)

        calculated.append(result)

        if index % 50 == 0 or index == len(groups):
            print(
                f"[{index}/{len(groups)}] "
                f"Indicators calculated"
            )

    df = pd.concat(
        calculated,
        ignore_index=True
    )

    df = add_relative_strength(df)

    df = df.replace(
        [np.inf, -np.inf],
        np.nan
    )

    # Latest indicators for each stock.

    latest = (
        df.groupby("symbol")
        .tail(1)
        .copy()
        .reset_index(drop=True)
    )

    latest["is_current_session"] = (
        latest["date"] == completed_session
    )

    latest["full_ma_history"] = (
        latest["history_bars"] >= 200
    )

    latest["history_52week_available"] = (
        latest["history_bars"] >= 253
    )

    # Benchmark is not an investment candidate.

    stocks = latest[
        latest["symbol"] != BENCHMARK
    ].copy()

    current = stocks[
        stocks["is_current_session"]
    ].copy()

    # ----------------------------------------------
    # Save complete indicator history
    # ----------------------------------------------

    df.to_csv(
        DATA / "technical_history.csv.gz",
        index=False,
        compression="gzip"
    )

    stocks.to_csv(
        DATA / "latest_indicators.csv",
        index=False
    )

    # ----------------------------------------------
    # Diagnostic report
    # ----------------------------------------------

    report = {
        "generated_at": datetime.now(
            timezone.utc
        ).isoformat(),
        "market_session": completed_session,
        "historical_records": int(len(df)),
        "total_stocks": int(len(stocks)),
        "current_stocks": int(len(current)),
        "sma_200_available": int(
            current["sma_200"].notna().sum()
        ),
        "sma_50_available": int(
            current["sma_50"].notna().sum()
        ),
        "rsi_available": int(
            current["rsi_14"].notna().sum()
        ),
        "macd_available": int(
            current["macd_signal"].notna().sum()
        ),
        "relative_volume_available": int(
            current["relative_volume_20"]
            .notna().sum()
        ),
        "relative_strength_available": int(
            current["relative_strength_20d_pct"]
            .notna().sum()
        ),
        "cmf_available": int(
            current["cmf_20"].notna().sum()
        ),
        "high_52week_available": int(
            current["prior_high_252"]
            .notna().sum()
        ),
        "stale_stocks": stocks.loc[
            ~stocks["is_current_session"],
            "symbol"
        ].tolist()
    }

    (DATA / "indicator_quality.json").write_text(
        json.dumps(report, indent=2),
        encoding="utf-8"
    )

    print("\n" + "=" * 65)
    print("TECHNICAL INDICATOR QUALITY REPORT")
    print("=" * 65)

    for name, value in report.items():

        if name not in ["generated_at", "stale_stocks"]:
            print(
                f"{name.replace('_', ' ').title()}: "
                f"{value}"
            )

    # ----------------------------------------------
    # Preliminary observations
    # ----------------------------------------------

    columns = [
        "symbol",
        "close",
        "return_1d_pct",
        "relative_volume_20",
        "rsi_14",
        "distance_sma_200_pct"
    ]

    print("\nTOP 10 DAILY PRICE INCREASES")

    print(
        current.nlargest(
            10,
            "return_1d_pct"
        )[columns]
        .round(2)
        .to_string(index=False)
    )

    print("\nTOP 10 RELATIVE VOLUME STOCKS")

    print(
        current.nlargest(
            10,
            "relative_volume_20"
        )[columns]
        .round(2)
        .to_string(index=False)
    )

    print("\n10 STOCKS CLOSEST TO THEIR 200-DAY SMA")

    near_ma = current.dropna(
        subset=["distance_sma_200_pct"]
    ).copy()

    near_ma["absolute_distance"] = (
        near_ma["distance_sma_200_pct"].abs()
    )

    print(
        near_ma.nsmallest(
            10,
            "absolute_distance"
        )[columns]
        .round(2)
        .to_string(index=False)
    )

    print("\nSaved: data/technical_history.csv.gz")
    print("Saved: data/latest_indicators.csv")
    print("Saved: data/indicator_quality.json")

    print(
        "\nPreliminary observations only. "
        "These are not buy recommendations."
    )

    return df, stocks, report


if __name__ == "__main__":
    run_indicator_engine()