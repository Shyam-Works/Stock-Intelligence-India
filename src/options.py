import pandas as pd
import os
import json
import time
import math
import requests

from pathlib import Path
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from dotenv import load_dotenv
from .scan_window import window

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

load_dotenv(ROOT / ".env")

HEADERS = {
    "APCA-API-KEY-ID": os.getenv("ALPACA_API_KEY"),
    "APCA-API-SECRET-KEY": os.getenv("ALPACA_SECRET_KEY")
}

DATA_URL = "https://data.alpaca.markets"
PAPER_URL = "https://paper-api.alpaca.markets"

NY = ZoneInfo("America/New_York")

START, NOW = window()
END = NOW - timedelta(minutes=20)

SETTINGS = json.loads((ROOT / "config/settings.json").read_text(encoding="utf-8"))
MAX_STOCKS = SETTINGS["scanner"]["maximum_research_candidates"]
MAX_CONTRACTS = 40
EXPIRATION_DAYS = 90

MAX_METADATA_PAGES = 15
MAX_CHAIN_PAGES = 15
MAX_TRADE_PAGES = 10
MAX_BAR_PAGES = 5

LARGE_PREMIUM = 100_000
EXCEPTIONAL_PREMIUM = 500_000
CLUSTER_PREMIUM = 250_000
CLUSTER_SECONDS = 60

MIN_BASELINE_BARS = 10
UNUSUAL_VOLUME_RATIO = 2

session = requests.Session()
session.headers.update(HEADERS)


# ==================================================
# 1. API REQUESTS
# ==================================================

def get_json(url, params=None):

    for attempt in range(4):

        try:
            response = session.get(
                url,
                params=params,
                timeout=60
            )

            # Conservative API pacing.
            time.sleep(0.4)

            if response.status_code == 200:
                return response.json()

            if response.status_code == 429:

                wait = 30 * (attempt + 1)

                print(f"Rate limited. Waiting {wait}s.")

                time.sleep(wait)
                continue

            if response.status_code >= 500:
                time.sleep(5 * (attempt + 1))
                continue

            raise RuntimeError(
                f"Alpaca HTTP {response.status_code}"
            )

        except requests.RequestException:

            if attempt == 3:
                raise RuntimeError(
                    "Network request failed"
                ) from None

            time.sleep(5 * (attempt + 1))

    raise RuntimeError("API retry limit reached")


def paginated_request(url, params, key, max_pages):

    params = dict(params)

    combined = None
    seen_tokens = set()
    complete = False

    for page in range(max_pages):

        data = get_json(url, params)
        records = data.get(key)
        if records is None:
            records = [] if key == "option_contracts" else {}

        if combined is None:

            combined = (
                [] if isinstance(records, list)
                else {}
            )

        if isinstance(records, list):

            if not isinstance(combined, list):
                raise RuntimeError("Unexpected API format")

            combined.extend(records)

        else:

            for name, value in records.items():

                if isinstance(value, list):

                    combined.setdefault(name, [])
                    combined[name].extend(value)

                else:
                    combined[name] = value

        token = data.get("next_page_token")

        if not token:
            complete = True
            break

        if token in seen_tokens:
            break

        seen_tokens.add(token)
        params["page_token"] = token

    return combined, {
        "pages": page + 1,
        "pagination_complete": complete
    }


# ==================================================
# 2. AUTOMATIC STOCK SELECTION
# ==================================================

def load_json(filename):

    return json.loads(
        (DATA / filename).read_text(
            encoding="utf-8"
        )
    )


def select_candidates():

    patterns = load_json(
        "pattern_signals.json"
    )["stocks"]

    anomalies = load_json(
        "market_anomalies.json"
    )

    lookup = {
        item["symbol"]: item
        for item in patterns
    }

    selected = {}

    def add(symbol, reason):

        if symbol in selected:

            if reason not in selected[symbol]["reasons"]:
                selected[symbol]["reasons"].append(reason)

            return

        if len(selected) >= MAX_STOCKS:
            return

        selected[symbol] = {
            "symbol": symbol,
            "reasons": [reason],
            "reference_price": lookup.get(
                symbol, {}
            ).get("close")
        }

    # Reserve independent financial discovery slots before technical selection.
    screen_path = DATA / "fundamental_screen.json"
    if screen_path.exists():
        screen = load_json("fundamental_screen.json")
        if screen.get("market_session") == load_json("market_data_quality.json")["latest_completed_session"]:
            for item in screen.get("candidates", [])[:min(6, MAX_STOCKS // 5)]:
                add(item["symbol"], "Independent fundamental screening")

    # The price/volume shortlist must be supported by this run's 24-hour bars.
    from .ranking import current_swing, intraday_events
    rolling = load_json('intraday_intelligence.json')
    if rolling.get('window_end') != NOW.isoformat():
        # Do not silently mix event windows; main.py shares the trigger across stages.
        raise RuntimeError('Intraday and options scan window mismatch; run main.py for a complete scan')
    r = {x['symbol']:x for x in rolling['stocks']}
    latest = pd.read_csv(DATA / 'latest_indicators.csv').set_index('symbol').to_dict('index')
    ranked = []
    for item in patterns:
        symbol = item['symbol']; row = r.get(symbol,{})
        score, setup, _, _, blockers = current_swing(item, latest.get(symbol,{}), row)
        unusual_score, events = intraday_events(row)
        ranked.append((symbol, score, setup and not blockers, unusual_score, events))
    for symbol, _, _, score, events in sorted(ranked,key=lambda x:(-x[3],x[0])):
        if score >= 30 and any(e.get('session')=='OVERNIGHT' for e in events):
            add(symbol,'24h overnight activity')
            if sum('24h overnight activity' in x['reasons'] for x in selected.values()) >= 6: break
    for symbol, _, _, score, _ in sorted(ranked,key=lambda x:(-x[3],x[0])):
        if score >= 30:
            add(symbol,'24h unusual price or volume activity')
            if sum('24h unusual price or volume activity' in x['reasons'] for x in selected.values()) >= 8: break
    for symbol, score, setup, _, _ in sorted(ranked,key=lambda x:(-x[1],x[0])):
        if setup and score >= 30:
            add(symbol,'Developing intraday swing opportunity')
            if sum('Developing intraday swing opportunity' in x['reasons'] for x in selected.values()) >= 10: break
    # Fill remaining slots with genuinely ranked current events before expanding historical research.
    for symbol, _, _, unusual_score, _ in sorted(ranked,key=lambda x:(-x[3],x[0])):
        if unusual_score >= 30: add(symbol,'Additional high-priority rolling-window research')
    if screen_path.exists() and screen.get('market_session') == load_json('market_data_quality.json')['latest_completed_session']:
        for item in screen.get('candidates',[]): add(item['symbol'],'Fundamental research (historical context)')
    # Unfilled research slots are acceptable. Do not pad with weak signals.
    if not selected:
        # Keep the enrichment pipeline valid on a closed market without inventing activity.
        for item in sorted(patterns,key=lambda x:x['symbol'])[:min(6,MAX_STOCKS)]:
            add(item['symbol'],'Context only; no current eligible activity')
    for symbol,item in selected.items():
        primary = r.get(symbol,{}).get('primary') or {}
        if primary:
            item['reference_price'] = primary['latest_price']
            item['reference_price_timestamp'] = primary['latest_bar_end']
    return list(selected.values())


# ==================================================
# 3. OPTIONS CONTRACT METADATA
# ==================================================

def get_contracts(symbol):

    today = NOW.astimezone(NY).date()

    contracts, coverage = paginated_request(
        f"{PAPER_URL}/v2/options/contracts",
        {
            "underlying_symbols": symbol,
            "status": "active",
            "expiration_date_gte":
                today.isoformat(),
            "expiration_date_lte": (
                today + timedelta(
                    days=EXPIRATION_DAYS
                )
            ).isoformat(),
            "limit": 1000
        },
        "option_contracts",
        MAX_METADATA_PAGES
    )

    metadata = {
        item["symbol"]: item
        for item in contracts
        if item.get("symbol")
    }

    return metadata, coverage


def get_option_chain(symbol):

    today = NOW.astimezone(NY).date()

    return paginated_request(
        f"{DATA_URL}/v1beta1/options/snapshots/{symbol}",
        {
            "feed": "indicative",
            "expiration_date_gte":
                today.isoformat(),
            "expiration_date_lte": (
                today + timedelta(
                    days=EXPIRATION_DAYS
                )
            ).isoformat(),
            "limit": 1000
        },
        "snapshots",
        MAX_CHAIN_PAGES
    )


def numeric(value):

    try:
        number = float(value)
        return number if math.isfinite(number) else None

    except (TypeError, ValueError):
        return None


def timestamp(value):

    if not value:
        return None

    try:
        result = pd.Timestamp(value)

        if pd.isna(result):
            return None

        if result.tzinfo is None:
            return None

        return result.tz_convert("UTC")

    except (TypeError, ValueError, OverflowError):
        return None
# ==================================================
# 4. INTELLIGENT CONTRACT SELECTION
# ==================================================

def select_contracts(metadata, snapshots, stock_price):

    eligible = []

    for symbol, snapshot in snapshots.items():

        contract = metadata.get(symbol)

        if not contract:
            continue

        strike = numeric(
            contract.get("strike_price")
        )

        multiplier = numeric(
            contract.get("size")
        )

        oi = numeric(
            contract.get("open_interest")
        )

        latest = snapshot.get("latestTrade") or {}

        trade_price = numeric(latest.get("p"))
        trade_size = numeric(latest.get("s"))

        trade_time = timestamp(latest.get("t"))

        if not strike or not multiplier:
            continue

        if trade_time is None:
            continue

        age_hours = (
            NOW - trade_time
        ).total_seconds() / 3600

        if age_hours > 120:
            continue
        # Snapshot/contract discovery may occur after trigger; actual trades are filtered to START..END.
        age_hours = max(age_hours, 0)

        estimated_premium = (
            trade_price * trade_size * multiplier
            if trade_price and trade_size
            else 0
        )

        moneyness_distance = (
            abs(strike / stock_price - 1)
            if stock_price else None
        )

        eligible.append({
            "symbol": symbol,
            "type": contract.get("type"),
            "strike": strike,
            "expiration": contract.get(
                "expiration_date"
            ),
            "multiplier": multiplier,
            "open_interest": oi,
            "open_interest_date": contract.get(
                "open_interest_date"
            ),
            "implied_volatility": numeric(
                snapshot.get("impliedVolatility")
            ),
            "latest_trade_time": latest.get("t"),
            "latest_trade_age_hours": age_hours,
            "latest_trade_premium":
                estimated_premium,
            "moneyness_distance":
                moneyness_distance
        })

    chosen = {}

    def add(items, count):

        for item in items[:count]:

            if len(chosen) >= MAX_CONTRACTS:
                break

            chosen[item["symbol"]] = item

    # Balance calls and puts.

    for option_type in ["call", "put"]:

        group = [
            item for item in eligible
            if item["type"] == option_type
        ]

        near_money = [
            item for item in group
            if item["moneyness_distance"] is not None
            and item["moneyness_distance"] <= 0.20
        ]

        # Active near-the-money contracts.

        add(
            sorted(
                near_money,
                key=lambda x: (
                    x["latest_trade_age_hours"]
                )
            ),
            8
        )

        # Largest observed latest trades.

        add(
            sorted(
                group,
                key=lambda x: x[
                    "latest_trade_premium"
                ],
                reverse=True
            ),
            5
        )

        # Contracts with substantial open interest.

        add(
            sorted(
                group,
                key=lambda x: (
                    x["open_interest"] or 0
                ),
                reverse=True
            ),
            5
        )

    # Fill remaining capacity with recent activity.

    add(
        sorted(
            eligible,
            key=lambda x: (
                x["latest_trade_age_hours"]
            )
        ),
        MAX_CONTRACTS
    )

    return list(chosen.values())


# ==================================================
# 5. HISTORICAL OPTIONS DATA
# ==================================================

def get_historical_bars(contracts):

    return paginated_request(
        f"{DATA_URL}/v1beta1/options/bars",
        {
            "symbols": ",".join(contracts),
            "timeframe": "1Day",
            "start": (
                END - timedelta(days=45)
            ).isoformat(),
            "end": END.isoformat(),
            "limit": 10000
        },
        "bars",
        MAX_BAR_PAGES
    )


def get_historical_trades(contracts):

    return paginated_request(
        f"{DATA_URL}/v1beta1/options/trades",
        {
            "symbols": ",".join(contracts),
            "start": (
                START
            ).isoformat(),
            "end": END.isoformat(),
            "limit": 10000
        },
        "trades",
        MAX_TRADE_PAGES
    )


# ==================================================
# 6. INDIVIDUAL TRANSACTION ANALYSIS
# ==================================================

def analyze_transactions(contract, trades):

    valid = []
    seen = set()
    duplicate_count = 0

    for trade in trades:

        price = numeric(trade.get("p"))
        size = numeric(trade.get("s"))

        trade_time = timestamp(trade.get("t"))

        if (
            price is None
            or size is None
            or price <= 0
            or size <= 0
            or trade_time is None
        ):
            continue

        if not (START <= trade_time <= END):
            continue
        identity = (str(trade.get("i")), trade_time.isoformat(), price, size, str(trade.get("x")), str(trade.get("c")))
        if identity in seen:
            duplicate_count += 1
            continue
        seen.add(identity)
        premium = (
            price
            * size
            * contract["multiplier"]
        )

        valid.append({
            "contract": contract["symbol"],
            "type": contract["type"],
            "strike": contract["strike"],
            "expiration": contract["expiration"],
            "price": price,
            "contracts_traded": size,
            "premium": round(premium, 2),
            "timestamp": trade_time.isoformat(),
            "trade_conditions": trade.get("c"),
            "exchange": trade.get("x"),
            "direction": "UNKNOWN"
        })

    valid.sort(
        key=lambda x: timestamp(x["timestamp"])
    )

    large = []

    for trade in valid:

        if trade["premium"] >= LARGE_PREMIUM:

            large.append({
                **trade,
                "severity": (
                    "EXCEPTIONAL"
                    if trade["premium"]
                    >= EXCEPTIONAL_PREMIUM
                    else "LARGE"
                )
            })

    return valid, large, duplicate_count


# ==================================================
# 7. TRANSACTION CLUSTER DETECTION
# ==================================================

def detect_clusters(trades):

    if not trades:
        return []

    clusters = []
    current = []

    def evaluate(group):

        if len(group) < 2:
            return

        premium = sum(
            trade["premium"]
            for trade in group
        )

        if premium < CLUSTER_PREMIUM:
            return

        clusters.append({
            "contract": group[0]["contract"],
            "type": group[0]["type"],
            "trade_count": len(group),
            "contracts_traded": sum(
                trade["contracts_traded"]
                for trade in group
            ),
            "combined_premium": round(
                premium, 2
            ),
            "first_trade": group[0]["timestamp"],
            "last_trade": group[-1]["timestamp"],
            "interpretation": (
                "Observed transaction cluster. "
                "Common buyer or order identity "
                "cannot be confirmed."
            )
        })

    for trade in trades:

        if not current:

            current = [trade]
            continue

        elapsed = (
            timestamp(trade["timestamp"])
            - timestamp(current[0]["timestamp"])
        ).total_seconds()

        if elapsed <= CLUSTER_SECONDS:

            current.append(trade)

        else:

            evaluate(current)
            current = [trade]

    evaluate(current)

    return clusters


# ==================================================
# 8. HISTORICAL VOLUME ANALYSIS
# ==================================================

def analyze_volume(contract, bars, completed_date):

    daily = {}

    for bar in bars:

        bar_time = timestamp(bar.get("t"))
        volume = numeric(bar.get("v"))

        if bar_time is None or volume is None:
            continue

        date = (
            bar_time.astimezone(NY)
            .date().isoformat()
        )

        # Compare completed sessions only.

        if date <= completed_date:
            daily[date] = volume

    dates = sorted(daily)

    if not dates:
        return None

    latest_date = dates[-1]
    latest_volume = daily[latest_date]

    previous = [
        daily[date]
        for date in dates[:-1]
    ][-20:]

    baseline = (
        sum(previous) / len(previous)
        if len(previous) >= MIN_BASELINE_BARS
        else None
    )

    ratio = (
        latest_volume / baseline
        if baseline and baseline > 0
        else None
    )

    oi = contract["open_interest"]

    volume_oi = (
        latest_volume / oi
        if oi and oi > 0
        else None
    )

    return {
        "contract": contract["symbol"],
        "type": contract["type"],
        "date": latest_date,
        "current_completed_session":
            latest_date == completed_date,
        "volume": latest_volume,
        "historical_bars": len(previous),
        "baseline_volume": baseline,
        "relative_volume": ratio,
        "open_interest": oi,
        "open_interest_date":
            contract["open_interest_date"],
        "volume_to_open_interest": volume_oi,
        "unusual_volume": (
            latest_date == completed_date
            and ratio is not None
            and ratio >= UNUSUAL_VOLUME_RATIO
        )
    }


# ==================================================
# 9. FULL OPTIONS INTELLIGENCE FOR ONE STOCK
# ==================================================

def analyze_stock(candidate, completed_date):

    symbol = candidate["symbol"]

    metadata, metadata_coverage = (
        get_contracts(symbol)
    )

    snapshots, chain_coverage = (
        get_option_chain(symbol)
    )

    selected = select_contracts(
        metadata,
        snapshots,
        candidate["reference_price"]
    )

    result = {
        **candidate,
        "status": "COMPLETED",
        "metadata_contracts": len(metadata),
        "chain_contracts": len(snapshots),
        "selected_contract_count": len(selected),
        "coverage": {
            "metadata": metadata_coverage,
            "chain": chain_coverage
        },
        "selected_contracts": selected,
        "large_transactions": [],
        "transaction_clusters": [],
        "volume_observations": [],
        "unusual_volume_contracts": []
    }

    if not selected:

        result["status"] = (
            "NO_ELIGIBLE_CONTRACTS"
        )

        return result

    symbols = [
        item["symbol"]
        for item in selected
    ]

    bars, bars_coverage = (
        get_historical_bars(symbols)
    )

    # Rotate small interleaved batches to limit symbol-order starvation.
    trades = {}
    batch_coverage = []
    for i in range(0, len(symbols), 8):
        batch = symbols[i:i+8]
        records, cover = get_historical_trades(batch)
        trades.update(records or {})
        batch_coverage.append({**cover, "contracts": batch})
    trades_coverage = {"pages": sum(x["pages"] for x in batch_coverage), "pagination_complete": all(x["pagination_complete"] for x in batch_coverage), "batches": batch_coverage}
    result["possible_duplicate_records_excluded"] = 0

    result["coverage"]["historical_bars"] = (
        bars_coverage
    )

    result["coverage"]["historical_trades"] = (
        trades_coverage
    )

    totals = defaultdict(
        lambda: {
            "transactions": 0,
            "contracts_traded": 0,
            "observed_premium": 0
        }
    )

    for contract in selected:

        name = contract["symbol"]
        option_type = contract["type"]

        valid, large, duplicates = analyze_transactions(
            contract,
            trades.get(name, [])
        )

        result["possible_duplicate_records_excluded"] += duplicates
        clusters = detect_clusters(valid)

        volume = analyze_volume(
            contract,
            bars.get(name, []),
            completed_date
        )

        totals[option_type]["transactions"] += len(valid)

        totals[option_type]["contracts_traded"] += sum(
            item["contracts_traded"]
            for item in valid
        )

        totals[option_type]["observed_premium"] += sum(
            item["premium"]
            for item in valid
        )

        result["large_transactions"].extend(
            large
        )

        result["transaction_clusters"].extend(
            clusters
        )

        if volume:

            result["volume_observations"].append(
                volume
            )

            if volume["unusual_volume"]:

                result[
                    "unusual_volume_contracts"
                ].append(volume)

    result["observed_totals"] = dict(totals)

    calls = totals["call"]["contracts_traded"]
    puts = totals["put"]["contracts_traded"]

    result["sample_call_put_ratio"] = (
        calls / puts if puts > 0 else None
    )

    result["large_transactions"].sort(
        key=lambda x: x["premium"],
        reverse=True
    )

    result["transaction_clusters"].sort(
        key=lambda x: x["combined_premium"],
        reverse=True
    )

    result["large_transaction_count"] = len(
        result["large_transactions"]
    )

    result["cluster_count"] = len(
        result["transaction_clusters"]
    )

    result["unusual_volume_count"] = len(
        result["unusual_volume_contracts"]
    )

    result["total_observed_trades"] = sum(
        item["transactions"]
        for item in totals.values()
    )

    # Keep the detailed report manageable.

    result["large_transactions"] = (
        result["large_transactions"][:20]
    )

    result["transaction_clusters"] = (
        result["transaction_clusters"][:20]
    )

    result["interpretation"] = (
        "Sampled options activity only. "
        "Premium is gross transaction value, "
        "not net investment or bullish money flow. "
        "Trade direction and buyer identity "
        "are unknown. Identical trade fingerprints are excluded conservatively; distinct identical prints may be undercounted."
    )

    return result


# ==================================================
# 10. RUN OPTIONS INTELLIGENCE ENGINE
# ==================================================

def run_options_engine():

    print("=" * 65)
    print("STOCK INTELLIGENCE - OPTIONS INTELLIGENCE")
    print("=" * 65)

    candidates = select_candidates()

    quality = load_json(
        "market_data_quality.json"
    )

    completed_date = quality[
        "latest_completed_session"
    ]

    print(f"\nResearch candidates: {len(candidates)}")
    print(f"Contract limit per stock: {MAX_CONTRACTS}")
    print(f"Completed market session: {completed_date}")

    results = []

    for index, candidate in enumerate(
        candidates, start=1
    ):

        symbol = candidate["symbol"]

        print(
            f"\n[{index}/{len(candidates)}] "
            f"Analyzing {symbol}"
        )

        print(
            "Reasons:",
            ", ".join(candidate["reasons"])
        )

        try:

            result = analyze_stock(
                candidate,
                completed_date
            )

            results.append(result)

            print(
                "Contracts discovered:",
                result.get("chain_contracts", 0)
            )

            print(
                "Contracts sampled:",
                result.get("selected_contract_count", 0)
            )

            print(
                "Transactions observed:",
                result.get("total_observed_trades", 0)
            )

            print(
                "Large transactions:",
                result.get("large_transaction_count", 0)
            )

            print(
                "Transaction clusters:",
                result.get("cluster_count", 0)
            )

            print(
                "Unusual volume contracts:",
                result.get("unusual_volume_count", 0)
            )

        except RuntimeError as exc:

            print(f"[WARNING] {symbol}: {exc}")

            results.append({
                **candidate,
                "status": "ERROR",
                "error": str(exc)
            })

        # Save progress after every company.

        output = {
            "generated_at": NOW.isoformat(),
            "historical_data_cutoff": END.isoformat(),
            "window_start": START.isoformat(),
            "window_end": NOW.isoformat(),
            "completed_market_session": completed_date,
            "candidate_count": len(candidates),
            "processed_count": len(results),
            "scan_complete": (
                len(results) == len(candidates)
            ),
            "stocks": results
        }

        (DATA / "options_intelligence.json").write_text(
            json.dumps(
                output,
                indent=2,
                allow_nan=False
            ),
            encoding="utf-8"
        )

    completed = [
        item for item in results
        if item["status"] == "COMPLETED"
    ]

    all_large = []
    all_clusters = []

    for item in completed:

        for trade in item["large_transactions"]:

            all_large.append({
                "underlying": item["symbol"],
                **trade
            })

        for cluster in item["transaction_clusters"]:

            all_clusters.append({
                "underlying": item["symbol"],
                **cluster
            })

    all_large.sort(
        key=lambda x: x["premium"],
        reverse=True
    )

    all_clusters.sort(
        key=lambda x: x["combined_premium"],
        reverse=True
    )

    print("\n" + "=" * 65)
    print("OPTIONS INTELLIGENCE SUMMARY")
    print("=" * 65)

    print(f"Stocks requested: {len(candidates)}")
    print(f"Stocks completed: {len(completed)}")

    print(
        "Total observed transactions:",
        sum(
            item.get("total_observed_trades", 0)
            for item in completed
        )
    )

    print(
        "Large transactions:",
        sum(
            item.get("large_transaction_count", 0)
            for item in completed
        )
    )

    print(
        "Significant clusters:",
        sum(
            item.get("cluster_count", 0)
            for item in completed
        )
    )

    print(
        "Unusual volume contracts:",
        sum(
            item.get("unusual_volume_count", 0)
            for item in completed
        )
    )

    print("\nTOP 10 LARGE OPTIONS TRANSACTIONS")
    print("-" * 65)

    for trade in all_large[:10]:

        print(
            f"{trade['underlying']} | "
            f"{trade['type']} | "
            f"Strike: ${trade['strike']:.2f} | "
            f"Expiration: {trade['expiration']} | "
            f"Premium: ${trade['premium']:,.2f} | "
            f"{trade['timestamp']}"
        )

    print("\nTOP 10 TRANSACTION CLUSTERS")
    print("-" * 65)

    for item in all_clusters[:10]:

        print(
            f"{item['underlying']} | "
            f"{item['contract']} | "
            f"{item['trade_count']} trades | "
            f"Premium: "
            f"${item['combined_premium']:,.2f} | "
            f"{item['first_trade']}"
        )

    print("\nSaved: data/options_intelligence.json")

    print(
        "\nObserved option premiums do not "
        "establish bullish or bearish trade direction."
    )

    return results


if __name__ == "__main__":
    run_options_engine()
