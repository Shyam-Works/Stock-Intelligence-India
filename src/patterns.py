
import json
import numpy as np
import pandas as pd

from pathlib import Path
from datetime import datetime, timezone
from .india import BENCHMARK

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

SETTINGS = json.loads(
    (ROOT / "config/settings.json").read_text()
)

CONFIG = SETTINGS["scanner"]


def number(row, key, default=np.nan):

    try:
        value = float(row.get(key, default))
        return value if np.isfinite(value) else default
    except (TypeError, ValueError):
        return default


# ==================================================
# 1. TRADING CHANNEL DETECTION
# ==================================================

def detect_channel(history, period=60):

    # Exclude current session when fitting the channel.
    window = history.iloc[:-1].tail(period)

    if len(window) < period:
        return None

    x = np.arange(len(window))

    highs = window["high"].to_numpy(dtype=float)
    lows = window["low"].to_numpy(dtype=float)
    closes = window["close"].to_numpy(dtype=float)

    if not np.isfinite(
        np.concatenate([highs, lows, closes])
    ).all():
        return None

    slope, intercept = np.polyfit(x, closes, 1)

    fitted = slope * x + intercept

    ss_res = np.sum((closes - fitted) ** 2)
    ss_tot = np.sum((closes - closes.mean()) ** 2)

    r_squared = (
        1 - ss_res / ss_tot
        if ss_tot > 0 else 0
    )

    upper_offset = np.quantile(
        highs - fitted, 0.90
    )

    lower_offset = np.quantile(
        lows - fitted, 0.10
    )

    upper_line = fitted + upper_offset
    lower_line = fitted + lower_offset

    containment = np.mean(
        (closes >= lower_line)
        & (closes <= upper_line)
    )

    current_x = len(window)

    centre = slope * current_x + intercept

    upper = centre + upper_offset
    lower = centre + lower_offset

    price = float(history.iloc[-1]["close"])

    if upper <= lower or lower <= 0:
        return None

    position = (price - lower) / (upper - lower)

    slope_pct = (
        slope * (period - 1)
        / closes.mean()
        * 100
    )

    support_touches = int(
        np.sum(
            np.abs(lows - lower_line)
            <= (upper_line - lower_line) * 0.15
        )
    )

    resistance_touches = int(
        np.sum(
            np.abs(highs - upper_line)
            <= (upper_line - lower_line) * 0.15
        )
    )

    return {
        "period": period,
        "slope_pct": float(slope_pct),
        "r_squared": float(r_squared),
        "containment": float(containment),
        "support": float(lower),
        "resistance": float(upper),
        "position": float(position),
        "support_touches": support_touches,
        "resistance_touches": resistance_touches
    }


# ==================================================
# 2. PATTERN RECOGNITION
# ==================================================

def analyze_stock(history):

    history = (
        history.sort_values("date")
        .reset_index(drop=True)
    )

    if len(history) < 2:
        return None

    current = history.iloc[-1]
    previous = history.iloc[-2]

    symbol = current["symbol"]

    close = number(current, "close")
    prev_close = number(previous, "close")
    low = number(current, "low")
    high = number(current, "high")

    change = number(current, "return_1d_pct")
    rvol = number(current, "relative_volume_20")
    rsi = number(current, "rsi_14")
    prev_rsi = number(previous, "rsi_14")

    atr = number(current, "atr_14")
    cmf = number(current, "cmf_20")
    obv = number(current, "obv_pressure_20")
    rs20 = number(current, "relative_strength_20d_pct")

    sma20 = number(current, "sma_20")
    sma50 = number(current, "sma_50")
    sma200 = number(current, "sma_200")

    signals = []
    risks = []

    def add_signal(name, category, points, evidence):

        signals.append({
            "name": name,
            "category": category,
            "points": points,
            "evidence": evidence
        })

    # ----------------------------------------------
    # A. Price breakouts
    # ----------------------------------------------

    for period, points in [
        (20, 12),
        (50, 16),
        (252, 22)
    ]:

        resistance = number(
            current, f"prior_high_{period}"
        )

        if (
            close > resistance
            and prev_close <= resistance
        ):

            breakout_pct = (
                close / resistance - 1
            ) * 100

            add_signal(
                f"{period}-day bullish breakout",
                "BREAKOUT",
                points,
                {
                    "resistance": resistance,
                    "close": close,
                    "breakout_pct": breakout_pct,
                    "relative_volume": rvol
                }
            )

    # ----------------------------------------------
    # B. Approaching resistance
    # ----------------------------------------------

    resistance20 = number(current, "prior_high_20")

    if (
        resistance20 > close
        and close >= resistance20 * 0.98
        and change > 0
        and rsi >= 50
    ):

        add_signal(
            "Approaching 20-day resistance",
            "BREAKOUT_WATCH",
            8,
            {
                "resistance": resistance20,
                "distance_pct": (
                    close / resistance20 - 1
                ) * 100
            }
        )

    # ----------------------------------------------
    # C. Moving average opportunities
    # ----------------------------------------------

    for period, threshold, points in [
        (20, 2, 5),
        (50, 2, 10),
        (100, 3, 10),
        (200, 3, 15)
    ]:

        ma = number(current, f"sma_{period}")
        previous_ma = number(
            previous, f"sma_{period}"
        )

        distance = number(
            current,
            f"distance_sma_{period}_pct"
        )

        slope = number(
            current,
            f"sma_{period}_slope_5d_pct"
        )

        if abs(distance) <= threshold:

            add_signal(
                f"Near {period}-day SMA",
                "MOVING_AVERAGE_WATCH",
                4 if period >= 50 else 2,
                {
                    "moving_average": ma,
                    "distance_pct": distance,
                    "slope_5d_pct": slope
                }
            )

        if (
            prev_close <= previous_ma
            and close > ma
            and change > 0
        ):

            add_signal(
                f"{period}-day SMA reclaim",
                "MOVING_AVERAGE_RECLAIM",
                points,
                {
                    "moving_average": ma,
                    "distance_pct": distance,
                    "relative_volume": rvol
                }
            )

        elif (
            prev_close >= previous_ma
            and low <= ma * 1.01
            and close > ma
            and change > 0
            and slope >= 0
            and distance <= threshold
        ):

            add_signal(
                f"{period}-day SMA bounce",
                "MOVING_AVERAGE_BOUNCE",
                points,
                {
                    "moving_average": ma,
                    "session_low": low,
                    "distance_pct": distance
                }
            )

    # ----------------------------------------------
    # D. Golden cross
    # ----------------------------------------------

    if (
        number(previous, "sma_50")
        <= number(previous, "sma_200")
        and sma50 > sma200
    ):

        add_signal(
            "Golden cross",
            "TREND_REVERSAL",
            18,
            {
                "sma_50": sma50,
                "sma_200": sma200
            }
        )

    # ----------------------------------------------
    # E. RSI recovery
    # ----------------------------------------------

    if prev_rsi <= 30 and rsi > 30:

        add_signal(
            "RSI oversold recovery",
            "REVERSAL",
            10,
            {
                "previous_rsi": prev_rsi,
                "current_rsi": rsi
            }
        )

    # ----------------------------------------------
    # F. MACD crossover
    # ----------------------------------------------

    macd = number(current, "macd")
    macd_signal = number(current, "macd_signal")

    if (
        number(previous, "macd")
        <= number(previous, "macd_signal")
        and macd > macd_signal
    ):

        add_signal(
            "Bullish MACD crossover",
            "MOMENTUM",
            10,
            {
                "macd": macd,
                "signal": macd_signal
            }
        )

    # ----------------------------------------------
    # G. Trading channel
    # ----------------------------------------------

    channel = detect_channel(history)

    if channel:

        valid_channel = (
            channel["slope_pct"] >= 3
            and channel["r_squared"] >= 0.50
            and channel["containment"] >= 0.75
            and channel["support_touches"] >= 2
            and channel["resistance_touches"] >= 2
        )

        if valid_channel:

            if (
                0 <= channel["position"] <= 0.25
                and change > 0
            ):

                add_signal(
                    "Ascending channel support bounce",
                    "CHANNEL",
                    18,
                    channel
                )

            elif channel["position"] > 1:

                add_signal(
                    "Ascending channel breakout",
                    "CHANNEL",
                    12,
                    channel
                )

            else:

                add_signal(
                    "Ascending channel detected",
                    "CHANNEL_WATCH",
                    4,
                    channel
                )

    # ----------------------------------------------
    # H. Consolidation breakout
    # ----------------------------------------------

    previous_band_rank = number(
        previous,
        "bb_width_percentile_120"
    )

    if (
        previous_band_rank <= 25
        and close > number(previous, "bb_upper")
        and rvol >= 1.3
        and change > 0
    ):

        add_signal(
            "Low-volatility consolidation breakout",
            "BREAKOUT",
            18,
            {
                "previous_band_width_percentile":
                    previous_band_rank,
                "relative_volume": rvol
            }
        )

    # ----------------------------------------------
    # I. Unusual price and volume activity
    # ----------------------------------------------

    daily_threshold = CONFIG[
        "daily_price_change_percent"
    ]

    volume_threshold = CONFIG[
        "relative_volume_threshold"
    ]

    if change >= daily_threshold:

        add_signal(
            "Significant bullish price movement",
            "UNUSUAL_ACTIVITY",
            12 if change < 10 else 18,
            {
                "daily_change_pct": change,
                "relative_volume": rvol
            }
        )

    if rvol >= volume_threshold and change > 0:

        add_signal(
            "Unusual bullish trading volume",
            "UNUSUAL_ACTIVITY",
            12 if rvol < 4 else 20,
            {
                "relative_volume": rvol,
                "daily_change_pct": change
            }
        )

    opening_gap = number(current, "opening_gap_pct")

    if opening_gap >= 3:

        add_signal(
            "Significant bullish opening gap",
            "UNUSUAL_ACTIVITY",
            10,
            {
                "opening_gap_pct": opening_gap,
                "daily_change_pct": change
            }
        )

    # ----------------------------------------------
    # J. Buying pressure estimates
    # ----------------------------------------------

    if cmf >= 0.15 and obv >= 0.15:

        add_signal(
            "Positive accumulation indicators",
            "BUYING_PRESSURE",
            10,
            {
                "cmf_20": cmf,
                "obv_pressure_20": obv
            }
        )

    if rs20 >= 5:

        add_signal(
            "Outperforming the market",
            "RELATIVE_STRENGTH",
            8,
            {
                "relative_strength_20d_pct": rs20
            }
        )

    if close > sma20 > sma50 > sma200:

        add_signal(
            "Bullish moving average alignment",
            "TREND",
            10,
            {
                "sma_20": sma20,
                "sma_50": sma50,
                "sma_200": sma200
            }
        )

    # ----------------------------------------------
    # K. Risk flags
    # ----------------------------------------------

    if rsi >= 75:
        risks.append("Elevated RSI")

    if change >= 15:
        risks.append(
            "Exceptional price surge; verify catalyst and data"
        )

    if close < sma200:
        risks.append("Price below 200-day SMA")

    if number(current, "atr_pct") >= 6:
        risks.append("High historical volatility")

    if number(current, "distance_sma_20_pct") >= 15:
        risks.append("Extended above 20-day SMA")

    if cmf < -0.15:
        risks.append("Negative money flow estimate")

    if rvol >= 2 and change < 0:
        risks.append("Elevated volume during price decline")

    if close < prev_close and low < number(
        current, "prior_low_20"
    ):
        risks.append("Potential support breakdown")

    if len(history) < 200:
        risks.append("Limited long-term price history")

    # ----------------------------------------------
    # L. Preliminary technical score
    # ----------------------------------------------

    # Cap correlated categories to reduce double counting.

    category_caps = {
        "BREAKOUT": 25,
        "BREAKOUT_WATCH": 8,
        "MOVING_AVERAGE_WATCH": 8,
        "MOVING_AVERAGE_RECLAIM": 20,
        "MOVING_AVERAGE_BOUNCE": 20,
        "TREND_REVERSAL": 18,
        "REVERSAL": 10,
        "MOMENTUM": 10,
        "CHANNEL": 18,
        "CHANNEL_WATCH": 4,
        "UNUSUAL_ACTIVITY": 30,
        "BUYING_PRESSURE": 10,
        "RELATIVE_STRENGTH": 8,
        "TREND": 10
    }

    category_scores = {}

    for signal in signals:

        category = signal["category"]

        category_scores[category] = (
            category_scores.get(category, 0)
            + signal["points"]
        )

    for category in category_scores:

        category_scores[category] = min(
            category_scores[category],
            category_caps.get(category, 10)
        )

    raw_score = sum(category_scores.values())

    technical_score = min(100, raw_score)

    return {
        "symbol": symbol,
        "date": current["date"],
        "close": close,
        "daily_change_pct": change,
        "relative_volume": rvol,
        "rsi": rsi,
        "atr": atr,
        "atr_pct": number(current, "atr_pct"),
        "sma_200": sma200,
        "distance_sma_200_pct": number(
            current, "distance_sma_200_pct"
        ),
        "relative_strength_20d_pct": rs20,
        "technical_score": technical_score,
        "signal_count": len(signals),
        "signals": signals,
        "risk_flags": risks,
        "channel": channel,
        "catalyst_status": "NOT_RESEARCHED"
    }


# ==================================================
# 3. SAFE JSON SERIALIZATION
# ==================================================

def clean_json(value):

    if isinstance(value, dict):
        return {
            key: clean_json(item)
            for key, item in value.items()
        }

    if isinstance(value, list):
        return [clean_json(item) for item in value]

    if isinstance(value, np.generic):
        return clean_json(value.item())

    if isinstance(value, float):
        return value if np.isfinite(value) else None

    return value


# ==================================================
# 4. RUN MARKET-WIDE PATTERN SCAN
# ==================================================

def run_pattern_engine():

    print("=" * 65)
    print("STOCK INTELLIGENCE - PATTERN RECOGNITION")
    print("=" * 65)

    history = pd.read_csv(
        DATA / "technical_history.csv.gz"
    )

    quality = json.loads(
        (DATA / "indicator_quality.json")
        .read_text(encoding="utf-8")
    )

    market_date = quality["market_session"]

    history = history[
        (history["date"] <= market_date)
        & (history["symbol"] != BENCHMARK)
    ].copy()

    groups = list(history.groupby("symbol"))

    results = []
    skipped = []

    print(f"\nStocks to analyze: {len(groups)}")
    print(f"Market session: {market_date}")

    for index, (symbol, stock) in enumerate(
        groups, start=1
    ):

        if stock["date"].max() != market_date:
            skipped.append(symbol)
            continue

        result = analyze_stock(stock)

        if result is not None:
            results.append(result)
        else:
            skipped.append(symbol)

        if index % 50 == 0 or index == len(groups):

            print(
                f"[{index}/{len(groups)}] "
                "Patterns analyzed"
            )

    results.sort(
        key=lambda item: (
            item["technical_score"],
            item["signal_count"]
        ),
        reverse=True
    )

    candidates = [
        item for item in results
        if item["signal_count"] > 0
    ]

    unusual = [
        item for item in candidates
        if any(
            signal["category"] == "UNUSUAL_ACTIVITY"
            for signal in item["signals"]
        )
    ]

    breakouts = [
        item for item in candidates
        if any(
            signal["category"] == "BREAKOUT"
            for signal in item["signals"]
        )
    ]

    ma_opportunities = [
        item for item in candidates
        if any(
            signal["category"] in {
                "MOVING_AVERAGE_RECLAIM",
                "MOVING_AVERAGE_BOUNCE"
            }
            for signal in item["signals"]
        )
    ]

    channels = [
        item for item in candidates
        if any(
            signal["category"] == "CHANNEL"
            for signal in item["signals"]
        )
    ]

    report = {
        "generated_at": datetime.now(
            timezone.utc
        ).isoformat(),
        "market_session": market_date,
        "stocks_analyzed": len(results),
        "stocks_with_signals": len(candidates),
        "unusual_activity_count": len(unusual),
        "breakout_count": len(breakouts),
        "moving_average_count": len(ma_opportunities),
        "channel_count": len(channels),
        "skipped_symbols": skipped
    }

    output = {
        "summary": report,
        "stocks": results
    }

    (DATA / "pattern_signals.json").write_text(
        json.dumps(
            clean_json(output),
            indent=2,
            allow_nan=False
        ),
        encoding="utf-8"
    )

    rows = []

    for item in results:

        row = {
            key: value
            for key, value in item.items()
            if key not in [
                "signals", "risk_flags", "channel"
            ]
        }

        row["detected_signals"] = " | ".join(
            signal["name"]
            for signal in item["signals"]
        )

        row["risk_flags"] = " | ".join(
            item["risk_flags"]
        )

        rows.append(row)

    pd.DataFrame(rows).to_csv(
        DATA / "pattern_signals.csv",
        index=False
    )

    print("\n" + "=" * 65)
    print("PATTERN RECOGNITION SUMMARY")
    print("=" * 65)

    for key, value in report.items():

        if key != "generated_at":
            print(
                f"{key.replace('_', ' ').title()}: "
                f"{value}"
            )

    def print_candidates(title, stocks, limit=10):

        print("\n" + title)
        print("-" * 65)

        if not stocks:
            print("No qualifying stocks.")
            return

        for stock in stocks[:limit]:

            print(
                f"\n{stock['symbol']} | "
                f"₹{stock['close']:.2f} | "
                f"Score: {stock['technical_score']}/100"
            )

            print(
                f"Daily change: "
                f"{stock['daily_change_pct']:+.2f}% | "
                f"RVOL: {stock['relative_volume']:.2f}x"
            )

            for signal in stock["signals"]:
                print(f"  + {signal['name']}")

            for risk in stock["risk_flags"]:
                print(f"  ! {risk}")

    print_candidates(
        "TOP TECHNICAL RESEARCH CANDIDATES",
        candidates
    )

    print_candidates(
        "UNUSUAL BULLISH ACTIVITY",
        unusual,
        5
    )

    print_candidates(
        "BULLISH BREAKOUTS",
        breakouts,
        5
    )

    print_candidates(
        "MOVING AVERAGE OPPORTUNITIES",
        ma_opportunities,
        5
    )

    print_candidates(
        "ASCENDING CHANNEL OPPORTUNITIES",
        channels,
        5
    )

    print("\nSaved: data/pattern_signals.json")
    print("Saved: data/pattern_signals.csv")

    print(
        "\nTechnical scores are experimental research "
        "priorities, not probabilities of profit."
    )

    return output


if __name__ == "__main__":
    run_pattern_engine()
