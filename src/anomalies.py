
import os
import json
import time
import requests
import pandas as pd
import numpy as np

from pathlib import Path
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

load_dotenv(ROOT / ".env")

NY = ZoneInfo("America/New_York")

BASE_URL = "https://data.alpaca.markets"

HEADERS = {
    "APCA-API-KEY-ID": os.getenv("ALPACA_API_KEY"),
    "APCA-API-SECRET-KEY": os.getenv(
        "ALPACA_SECRET_KEY"
    )
}

SETTINGS = json.loads(
    (ROOT / "config/settings.json")
    .read_text(encoding="utf-8")
)

CONFIG = SETTINGS["scanner"]

BATCH_SIZE = 100

session = requests.Session()
session.headers.update(HEADERS)


# ==================================================
# API REQUESTS
# ==================================================

def get_json(url, params=None):

    for attempt in range(4):

        try:
            response = session.get(
                url,
                params=params,
                timeout=45
            )

            if response.status_code == 200:
                return response.json()

            if response.status_code == 429:

                wait = 30 * (attempt + 1)

                print(
                    f"Rate limit. Waiting {wait}s."
                )

                time.sleep(wait)
                continue

            if response.status_code >= 500:
                time.sleep(5 * (attempt + 1))
                continue

            raise RuntimeError(
                f"HTTP {response.status_code}"
            )

        except requests.RequestException:

            if attempt == 3:
                raise RuntimeError(
                    "Network request failed"
                ) from None

            time.sleep(5 * (attempt + 1))

    raise RuntimeError("Retry limit reached")


# ==================================================
# LOAD UNIVERSE AND HISTORICAL REFERENCE DATA
# ==================================================

def load_inputs():

    universe = json.loads(
        (DATA / "universe.json")
        .read_text(encoding="utf-8")
    )

    symbols = sorted({
        item["symbol"]
        for item in universe["stocks"]
    })

    historical = pd.read_csv(
        DATA / "historical_prices.csv.gz"
    )

    historical["date"] = (
        historical["date"].astype(str)
    )

    historical = historical.sort_values(
        ["symbol", "date"]
    )

    history = {
        symbol: group.reset_index(drop=True)
        for symbol, group
        in historical.groupby("symbol")
    }

    indicators = pd.read_csv(
        DATA / "latest_indicators.csv"
    )

    latest = (
        indicators.set_index("symbol")
        .to_dict(orient="index")
    )

    return symbols, history, latest


# ==================================================
# DOWNLOAD MARKET SNAPSHOTS
# ==================================================

def download_snapshots(symbols, feed):

    print(f"\nLoading {feed.upper()} snapshots...")

    snapshots = {}
    failures = []

    batches = [
        symbols[i:i + BATCH_SIZE]
        for i in range(0, len(symbols), BATCH_SIZE)
    ]

    for index, batch in enumerate(
        batches, start=1
    ):

        try:

            response = get_json(
                f"{BASE_URL}/v2/stocks/snapshots",
                {
                    "symbols": ",".join(batch),
                    "feed": feed
                }
            )

            records = response.get(
                "snapshots", response
            )

            valid = {
                symbol: records[symbol]
                for symbol in batch
                if isinstance(
                    records.get(symbol), dict
                )
            }

            snapshots.update(valid)

            print(
                f"[{index}/{len(batches)}] "
                f"{len(valid)}/{len(batch)} received"
            )

        except RuntimeError as exc:

            failures.append({
                "batch": index,
                "symbols": batch,
                "error": str(exc)
            })

            print(
                f"[WARNING] {feed}: {exc}"
            )

        time.sleep(0.4)

    return snapshots, failures


# ==================================================
# MARKET SESSION CLASSIFICATION
# ==================================================

def classify_session(timestamp, calendar=None):

    local = timestamp.astimezone(NY)

    minute = local.hour * 60 + local.minute

    if calendar is not None:
        day = local.date()
        if minute >= 1200 or minute < 240:
            target = day + timedelta(days=1) if minute >= 1200 else day
            return "OVERNIGHT" if target.isoformat() in calendar else "CLOSED_OR_UNKNOWN"
        entry = calendar.get(day.isoformat())
        if not entry:
            return "CLOSED_OR_UNKNOWN"
        def minutes(value):
            h,m = map(int,value.split(':')[:2]); return h*60+m
        if minute < minutes(entry['open']): return "PRE_MARKET"
        if minute < minutes(entry['close']): return "REGULAR"
        return "AFTER_HOURS"
    if minute >= 1200 or minute < 240:
        return "OVERNIGHT"

    if minute < 570:
        return "PRE_MARKET"

    if minute < 960:
        return "REGULAR"

    return "AFTER_HOURS"


def get_reference_close(
    history, timestamp, market_session
):

    if history is None or history.empty:
        return None, None

    local = timestamp.astimezone(NY)

    date = local.date().isoformat()

    # Evening trading is compared against
    # the latest available completed close.
    same_day_allowed = (
        market_session == "AFTER_HOURS"
        or (
            market_session == "OVERNIGHT"
            and local.hour >= 20
        )
    )

    if same_day_allowed:

        eligible = history[
            history["date"] <= date
        ]

    else:

        eligible = history[
            history["date"] < date
        ]

    if eligible.empty:
        return None, None

    reference = eligible.iloc[-1]

    return (
        float(reference["close"]),
        reference["date"]
    )


# ==================================================
# EXTRACT PRICE AND TIMESTAMP
# ==================================================

def extract_trade(snapshot):

    trade = snapshot.get("latestTrade") or {}

    price = trade.get("p")
    timestamp = trade.get("t")

    if not price or not timestamp:
        return None

    try:

        timestamp = pd.Timestamp(
            timestamp
        ).to_pydatetime(warn=False)

        if timestamp.tzinfo is None:
            return None

        age_minutes = (
            datetime.now(timezone.utc)
            - timestamp
        ).total_seconds() / 60

        if age_minutes < -1:
            return None

        return {
            "price": float(price),
            "timestamp": timestamp,
            "age_minutes": max(0, age_minutes)
        }

    except (TypeError, ValueError):
        return None


# ==================================================
# ANALYZE INDIVIDUAL SNAPSHOT
# ==================================================

def analyze_snapshot(
    symbol, snapshot, history, feed, calendar=None
):

    trade = extract_trade(snapshot)

    if trade is None:
        return None

    market_session = classify_session(
        trade["timestamp"], calendar
    )

    reference_price, reference_date = (
        get_reference_close(
            history,
            trade["timestamp"],
            market_session
        )
    )

    if not reference_price:
        return None

    local = trade["timestamp"].astimezone(NY)
    reference_is_same_day = reference_date == local.date().isoformat()
    reference_warning = ("Same-day completed close unavailable; move uses older close, not isolated extended-hours return"
        if (market_session == "AFTER_HOURS" or (market_session == "OVERNIGHT" and local.hour >= 20 and local.weekday() < 5)) and not reference_is_same_day else None)
    if calendar:
        day = local.date().isoformat()
        allow_same = market_session == "AFTER_HOURS" or (market_session == "OVERNIGHT" and local.hour >= 20)
        dates = [d for d in calendar if d < day or (allow_same and d == day)]
        if dates and reference_date != max(dates):
            reference_warning = "Expected completed reference session missing; return is not an isolated session move"
    change = (
        trade["price"] / reference_price - 1
    ) * 100

    daily_bar = snapshot.get("dailyBar") or {}

    timestamp_et = (
        trade["timestamp"]
        .astimezone(NY)
    )

    return {
        "symbol": symbol,
        "feed": feed,
        "market_session": market_session,
        "price": trade["price"],
        "reference_close": reference_price,
        "reference_date": reference_date,
        "reference_warning": reference_warning,
        "change_pct": change,
        "timestamp_utc": (
            trade["timestamp"].isoformat()
        ),
        "timestamp_et": timestamp_et.isoformat(),
        "age_minutes": trade["age_minutes"],
        "reported_daily_bar_volume":
            daily_bar.get("v"),
        "reported_daily_bar_timestamp":
            daily_bar.get("t")
    }


# ==================================================
# ANOMALY CLASSIFICATION
# ==================================================

def classify_anomaly(observation):

    if observation is None:
        return []

    change = observation["change_pct"]
    market_session = observation["market_session"]
    age = observation["age_minutes"]

    alerts = []
    if observation.get("reference_warning") or market_session == "CLOSED_OR_UNKNOWN":
        return []

    # Old observations must not appear as live alerts.
    if age > CONFIG.get("max_alert_age_hours", 24) * 60:
        return []

    if market_session == "OVERNIGHT":

        threshold = CONFIG[
            "overnight_gap_percent"
        ]

        if change >= threshold:

            if change >= 8:
                severity = "EXCEPTIONAL"
            elif change >= 5:
                severity = "HIGH"
            else:
                severity = "MODERATE"

            alerts.append({
                "type": "OVERNIGHT_BULLISH_MOVEMENT",
                "severity": severity,
                "change_pct": change,
                "evidence": observation
            })

    elif change >= 3:

        if change >= 10:
            severity = "EXCEPTIONAL"
        elif change >= 5:
            severity = "HIGH"
        else:
            severity = "MODERATE"

        alerts.append({
            "type": f"{market_session}_BULLISH_MOVEMENT",
            "severity": severity,
            "change_pct": change,
            "evidence": observation
        })

    return alerts


# ==================================================
# COMPLETED DAILY VOLUME ANOMALIES
# ==================================================

def analyze_daily_volume(symbol, indicators):

    if not indicators:
        return None

    if not indicators.get(
        "is_current_session", False
    ):
        return None

    relative_volume = indicators.get(
        "relative_volume_20"
    )

    daily_change = indicators.get(
        "return_1d_pct"
    )

    if (
        pd.isna(relative_volume)
        or pd.isna(daily_change)
    ):
        return None

    if relative_volume < 2 or daily_change <= 0:
        return None

    return {
        "symbol": symbol,
        "type": "UNUSUAL_DAILY_VOLUME",
        "severity": (
            "HIGH" if relative_volume >= 4
            else "MODERATE"
        ),
        "date": indicators.get("date"),
        "daily_change_pct": float(daily_change),
        "relative_volume": float(relative_volume),
        "volume": indicators.get("volume"),
        "average_volume_20": indicators.get(
            "average_volume_20"
        ),
        "close": indicators.get("close")
    }


# ==================================================
# LIVE VS DELAYED PRICE OBSERVATIONS
# ==================================================

def compare_feeds(live, delayed):

    if live is None or delayed is None:
        return None
    if live.get("reference_warning") or delayed.get("reference_warning") or live.get("market_session") == "CLOSED_OR_UNKNOWN":
        return None

    if live["age_minutes"] > 10:
        return None

    if delayed["age_minutes"] > 40:
        return None

    if (
        live["market_session"]
        != delayed["market_session"]
    ):
        return None

    if (
        live["age_minutes"]
        > delayed["age_minutes"]
    ):
        return None

    if (
        live["reference_date"]
        != delayed["reference_date"]
    ):
        return None

    difference = (
        live["price"] / delayed["price"] - 1
    ) * 100

    if difference < 2:
        return None

    return {
        "type": "LIVE_VS_DELAYED_PRICE_INCREASE",
        "difference_pct": difference,
        "live_price": live["price"],
        "delayed_price": delayed["price"],
        "live_timestamp": live["timestamp_et"],
        "delayed_timestamp":
            delayed["timestamp_et"],
        "interpretation": (
            "Possible recent momentum. "
            "Different exchange coverage and "
            "trade timestamps can affect "
            "this comparison."
        )
    }


# ==================================================
# SAFE JSON SERIALIZATION
# ==================================================

def clean_json(value):

    if isinstance(value, dict):
        return {
            key: clean_json(item)
            for key, item in value.items()
        }

    if isinstance(value, list):
        return [
            clean_json(item)
            for item in value
        ]

    if isinstance(value, np.generic):
        return clean_json(value.item())

    if isinstance(value, float):
        return value if np.isfinite(value) else None

    return value


# ==================================================
# MAIN ANOMALY SCANNER
# ==================================================

def verify_overnight_bar(symbol, evidence):
    t = pd.Timestamp(evidence['timestamp_utc'])
    start=t.floor('h'); end=min(start+pd.Timedelta(hours=1),pd.Timestamp.now(tz='UTC')-pd.Timedelta(minutes=20))
    if end<=start or t>end: return {'status':'TOO_RECENT_FOR_HISTORICAL_CHECK'}
    try:
        data=get_json(f"{BASE_URL}/v2/stocks/{symbol}/bars",{'timeframe':'1Hour','start':start.isoformat(),'end':end.isoformat(),'feed':'boats','adjustment':'raw','limit':10})
        rows=data.get('bars') or []
        if not rows: return {'status':'NO_BOATS_BAR'}
        row=next((r for r in rows if pd.Timestamp(r['t'])<=t<pd.Timestamp(r['t'])+pd.Timedelta(hours=1)),None)
        if not row: return {'status':'NO_MATCHING_HOUR'}
        return {'status':'SAME_PROVIDER_RANGE_MATCH' if row['l']<=evidence['price']<=row['h'] else 'RANGE_MISMATCH','bar_timestamp':row['t'],'volume':row.get('v'),'trade_count':row.get('n'),'low':row['l'],'high':row['h'],'note':'Same provider only; does not independently validate trade or establish liquidity.'}
    except (RuntimeError,KeyError,TypeError,ValueError): return {'status':'UNAVAILABLE'}


def run_anomaly_scanner():

    print("=" * 65)
    print("STOCK INTELLIGENCE - MARKET ANOMALIES")
    print("=" * 65)

    symbols, history, indicators = load_inputs()

    print(f"\nStocks to monitor: {len(symbols)}")

    now_et = datetime.now(NY)
    try:
        calendar_rows = get_json("https://paper-api.alpaca.markets/v2/calendar", {"start": (now_et.date()-timedelta(days=10)).isoformat(), "end": (now_et.date()+timedelta(days=3)).isoformat()})
        calendar = {r["date"]:r for r in calendar_rows}
    except (RuntimeError, KeyError, TypeError):
        calendar = None
        print("[WARNING] Exchange calendar unavailable; clock-based labels only")

    feeds = [
        "delayed_sip",
        "iex",
        "overnight"
    ]

    feed_data = {}
    coverage = {}

    for feed in feeds:

        snapshots, failures = download_snapshots(
            symbols, feed
        )

        feed_data[feed] = snapshots

        coverage[feed] = {
            "requested": len(symbols),
            "received": len(snapshots),
            "failed_batches": failures
        }

    results = []
    all_observations = {}

    for symbol in symbols:

        observations = {}
        alerts = []

        for feed in feeds:

            snapshot = feed_data[feed].get(
                symbol, {}
            )

            observation = analyze_snapshot(
                symbol,
                snapshot,
                history.get(symbol),
                feed, calendar
            )

            if observation:
                observations[feed] = observation

        # Prefer consolidated SIP for primary
        # regular-session anomaly detection.

        primary = observations.get(
            "delayed_sip"
        )

        live = observations.get("iex")

        overnight = observations.get(
            "overnight"
        )

        if primary and primary["age_minutes"] <= 40:
            alerts.extend(
                classify_anomaly(primary)
            )

        elif live and live["age_minutes"] <= 15:
            alerts.extend(
                classify_anomaly(live)
            )

        if overnight:

            overnight_alerts = classify_anomaly(
                overnight
            )

            alerts.extend(
                alert for alert in overnight_alerts
                if alert["type"] ==
                "OVERNIGHT_BULLISH_MOVEMENT"
            )

        daily_volume = analyze_daily_volume(
            symbol,
            indicators.get(symbol)
        )

        if daily_volume:
            alerts.append(daily_volume)

        recent_momentum = compare_feeds(
            live, primary
        )

        if recent_momentum:
            alerts.append(recent_momentum)

        all_observations[symbol] = observations
        if not alerts:
            continue

        movement_values = [
            alert.get(
                "change_pct",
                alert.get(
                    "daily_change_pct",
                    alert.get("difference_pct", 0)
                )
            )
            for alert in alerts
        ]

        results.append({
            "symbol": symbol,
            "maximum_detected_move_pct": max(
                movement_values,
                default=0
            ),
            "alerts": alerts,
            "observations": observations,
            "catalyst_status": "NOT_RESEARCHED",
            "requires_price_verification": True
        })

    results.sort(
        key=lambda item: item[
            "maximum_detected_move_pct"
        ],
        reverse=True
    )

    overnight_alerts = []

    for item in results:

        for alert in item["alerts"]:

            if alert["type"] == (
                "OVERNIGHT_BULLISH_MOVEMENT"
            ):

                overnight_alerts.append({
                    "symbol": item["symbol"],
                    **alert
                })

    overnight_alerts.sort(
        key=lambda item: item["change_pct"],
        reverse=True
    )

    # Corroborate a bounded number of recent overnight prints against same-provider BOATS hourly bars.
    for alert in overnight_alerts[:10]:
        alert["evidence"]["overnight_bar_check"] = verify_overnight_bar(alert["symbol"], alert["evidence"])
    summary = {
        "calendar_status": "AVAILABLE" if calendar else "CLOCK_ONLY",
        "generated_at": datetime.now(
            timezone.utc
        ).isoformat(),
        "stocks_requested": len(symbols),
        "stocks_with_alerts": len(results),
        "overnight_alert_count": len(
            overnight_alerts
        ),
        "feed_coverage": coverage
    }

    output = {
        "summary": summary,
        "stocks": results,
        "all_observations": all_observations,
        "overnight_alerts": overnight_alerts
    }

    (DATA / "market_anomalies.json").write_text(
        json.dumps(
            clean_json(output),
            indent=2,
            allow_nan=False
        ),
        encoding="utf-8"
    )

    rows = []

    for item in results:

        rows.append({
            "symbol": item["symbol"],
            "maximum_detected_move_pct":
                item["maximum_detected_move_pct"],
            "alert_count": len(item["alerts"]),
            "alert_types": " | ".join(
                alert["type"]
                for alert in item["alerts"]
            ),
            "catalyst_status":
                item["catalyst_status"]
        })

    pd.DataFrame(
        rows,
        columns=[
            "symbol",
            "maximum_detected_move_pct",
            "alert_count",
            "alert_types",
            "catalyst_status"
        ]
    ).to_csv(
        DATA / "market_anomalies.csv",
        index=False
    )

    print("\n" + "=" * 65)
    print("MARKET ANOMALY SUMMARY")
    print("=" * 65)

    print(f"Stocks requested: {len(symbols)}")
    print(f"Stocks with alerts: {len(results)}")
    print(
        f"Overnight alerts: "
        f"{len(overnight_alerts)}"
    )

    print("\nFEED COVERAGE")

    for feed, item in coverage.items():

        print(
            f"{feed}: "
            f"{item['received']}/"
            f"{item['requested']} snapshots | "
            f"Failed batches: "
            f"{len(item['failed_batches'])}"
        )

    print("\nTOP 15 UNUSUAL BULLISH MOVEMENTS")
    print("-" * 65)

    for item in results[:15]:

        print(
            f"\n{item['symbol']} | "
            f"Detected movement: "
            f"+{item['maximum_detected_move_pct']:.2f}%"
        )

        for alert in item["alerts"]:

            print(f"  + {alert['type']}")

            evidence = alert.get("evidence")

            if evidence:

                print(
                    f"    Price: "
                    f"${evidence['price']:.2f}"
                )

                print(
                    f"    Reference: "
                    f"${evidence['reference_close']:.2f} "
                    f"({evidence['reference_date']})"
                )

                print(
                    f"    Trade time: "
                    f"{evidence['timestamp_et']}"
                )

                print(
                    f"    Data age: "
                    f"{evidence['age_minutes']:.1f} min"
                )

            if alert["type"] == "UNUSUAL_DAILY_VOLUME":

                print(
                    f"    Relative volume: "
                    f"{alert['relative_volume']:.2f}x"
                )

        print("  Catalyst: NOT RESEARCHED")

    print("\nTOP 10 OVERNIGHT MOVEMENTS")
    print("-" * 65)

    for alert in overnight_alerts[:10]:

        evidence = alert["evidence"]

        print(
            f"{alert['symbol']} | "
            f"+{alert['change_pct']:.2f}% | "
            f"${evidence['price']:.2f} | "
            f"{alert['severity']} | "
            f"{evidence['timestamp_et']}"
        )

    print("\nSaved: data/market_anomalies.json")
    print("Saved: data/market_anomalies.csv")

    print(
        "\nAnomalies require independent "
        "price and catalyst verification."
    )

    return output


if __name__ == "__main__":
    run_anomaly_scanner()
