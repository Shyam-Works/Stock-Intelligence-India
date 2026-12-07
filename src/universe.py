
import os
import io
import json
import time
import requests
import pandas as pd

from pathlib import Path
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]

load_dotenv(ROOT / ".env")

CACHE = ROOT / "cache"
DATA = ROOT / "data"

CACHE.mkdir(exist_ok=True)
DATA.mkdir(exist_ok=True)

SETTINGS = json.loads(
    (ROOT / "config/settings.json").read_text()
)

CONFIG = SETTINGS["universe"]

PROFILE_CACHE = CACHE / "company_profiles.json"

SP500_URL = (
    "https://raw.githubusercontent.com/datasets/"
    "s-and-p-500-companies/main/data/constituents.csv"
)

MASSIVE_KEY = os.getenv("MASSIVE_API_KEY")
FINNHUB_KEY = os.getenv("FINNHUB_API_KEY")
ALPACA_KEY = os.getenv("ALPACA_API_KEY")
ALPACA_SECRET = os.getenv("ALPACA_SECRET_KEY")

session = requests.Session()


def get_json(url, headers=None, params=None):

    try:
        response = session.get(
            url,
            headers=headers,
            params=params,
            timeout=45
        )

        if response.status_code != 200:
            raise RuntimeError(
                f"HTTP {response.status_code}"
            )

        return response.json()

    except requests.RequestException as exc:
        raise RuntimeError(
            type(exc).__name__
        ) from None


def load_profile_cache():

    if PROFILE_CACHE.exists():
        return json.loads(
            PROFILE_CACHE.read_text()
        )

    # Recover last known eligible additional profiles if the cache was lost.
    old = DATA / "universe.json"
    if old.exists():
        prior = json.loads(old.read_text(encoding="utf-8"))
        return {r["symbol"]:{"name":r["name"],"sector":r["sector"],"market_cap":r["market_cap"],"checked_at":r.get("profile_last_valid_at") or prior["generated_at"],"status":"AVAILABLE"} for r in prior.get("stocks",[]) if r.get("source")=="ADDITIONAL_LARGE_CAP" and r.get("market_cap")}
    return {}


def save_profile_cache(profiles):

    tmp = PROFILE_CACHE.with_suffix(".tmp")
    tmp.write_text(json.dumps(profiles, indent=2), encoding="utf-8")
    tmp.replace(PROFILE_CACHE)


def get_sp500():

    print("\nLoading S&P 500 constituents...")

    response = session.get(
        SP500_URL,
        timeout=30
    )

    if response.status_code != 200:
        raise RuntimeError(
            "S&P 500 source unavailable"
        )

    df = pd.read_csv(
        io.StringIO(response.text)
    )

    if len(df) < 450:
        raise RuntimeError(
            "Unexpected S&P 500 constituent count"
        )

    stocks = {}

    for _, row in df.iterrows():

        symbol = str(row["Symbol"])

        stocks[symbol] = {
            "symbol": symbol,
            "name": str(row["Security"]),
            "sector": str(row["GICS Sector"]),
            "source": "SP500",
            "market_cap": None
        }

    print(f"S&P 500 securities: {len(stocks)}")

    return stocks


def get_active_assets():

    print("\nLoading active US-listed assets...")

    data = get_json(
        "https://paper-api.alpaca.markets/v2/assets",
        headers={
            "APCA-API-KEY-ID": ALPACA_KEY,
            "APCA-API-SECRET-KEY": ALPACA_SECRET
        },
        params={
            "status": "active",
            "asset_class": "us_equity"
        }
    )

    assets = {}

    for item in data:

        if item.get("exchange") not in {
            "NASDAQ", "NYSE", "AMEX", "ARCA", "BATS"
        }:
            continue

        if not item.get("tradable"):
            continue

        symbol = item.get("symbol")

        if symbol:
            assets[symbol] = item

    print(f"Active eligible assets: {len(assets)}")

    return assets


def get_common_stock_symbols():

    print("\nLoading common stock classifications...")

    records = get_json(
        "https://finnhub.io/api/v1/stock/symbol",
        headers={
            "X-Finnhub-Token": FINNHUB_KEY
        },
        params={"exchange": "US"}
    )

    symbols = {
        item["symbol"]
        for item in records
        if item.get("symbol")
        and item.get("type") == "Common Stock"
    }

    if not symbols:
        raise RuntimeError(
            "Common stock classifications unavailable"
        )

    print(f"Common stock symbols: {len(symbols)}")

    return symbols


def get_grouped_market():

    print("\nLoading market-wide daily prices...")

    # Daily market access may lag the current US trading date.
    # UTC rolls over several hours before New York does.
    today = datetime.now(ZoneInfo("America/New_York")).date()

    for offset in range(1, 11):

        date = today - timedelta(days=offset)

        if date.weekday() >= 5:
            continue

        url = (
            "https://api.massive.com/v2/aggs/"
            "grouped/locale/us/market/stocks/"
            f"{date.isoformat()}"
        )

        print(f"Requesting Massive grouped daily prices: {date}")
        try:
            data = get_json(
                url,
                headers={
                    "Authorization": f"Bearer {MASSIVE_KEY}"
                },
                params={
                    "adjusted": "true",
                    "include_otc": "false"
                }
            )
        except RuntimeError as exc:
            raise RuntimeError(
                f"Massive grouped daily prices for {date}: {exc}. "
                "Check date availability and API permissions if HTTP 403."
            ) from None

        rows = data.get("results") or []

        if rows:
            print(f"Market date: {date}")
            print(f"Market securities: {len(rows)}")
            return date.isoformat(), rows

        time.sleep(13)

    raise RuntimeError(
        "No completed market session found"
    )


def get_company_profile(symbol):

    data = get_json(
        "https://finnhub.io/api/v1/stock/profile2",
        headers={
            "X-Finnhub-Token": FINNHUB_KEY
        },
        params={"symbol": symbol}
    )

    if not data or not data.get("marketCapitalization"):
        return None

    # Finnhub reports market capitalization in millions.
    market_cap = (
        float(data["marketCapitalization"]) * 1_000_000
    )

    if data.get("currency") != "USD":
        return None

    return {
        "name": data.get("name", symbol),
        "sector": data.get("finnhubIndustry", "Unknown"),
        "market_cap": market_cap,
        "checked_at": datetime.now(
            timezone.utc
        ).isoformat()
    }


def is_fresh(profile):

    try:
        checked = datetime.fromisoformat(
            profile["checked_at"]
        )

        age = datetime.now(timezone.utc) - checked

        return age < timedelta(
            days=CONFIG.get("unavailable_retry_days", 14) if profile.get("status") == "UNAVAILABLE" else CONFIG["refresh_days"]
        )

    except (KeyError, ValueError, TypeError):
        return False


def build_universe():

    print("=" * 60)
    print("STOCK INTELLIGENCE - UNIVERSE DISCOVERY")
    print("=" * 60)

    sp500 = get_sp500()
    assets = get_active_assets()
    common_stocks = get_common_stock_symbols()

    market_date, market_rows = get_grouped_market()

    profiles = load_profile_cache()

    candidates = []

    for row in market_rows:

        symbol = row.get("T")
        price = row.get("c") or 0
        volume = row.get("v") or 0

        dollar_volume = price * volume

        if symbol in sp500:
            continue

        if symbol not in assets:
            continue

        if symbol not in common_stocks:
            continue

        if price < CONFIG["minimum_price"]:
            continue

        if dollar_volume < CONFIG[
            "minimum_daily_dollar_volume"
        ]:
            continue

        candidates.append({
            "symbol": symbol,
            "price": price,
            "volume": volume,
            "dollar_volume": dollar_volume
        })

    candidates.sort(
        key=lambda item: item["dollar_volume"],
        reverse=True
    )

    print(
        f"\nAdditional liquid candidates: {len(candidates)}"
    )

    pending = [
        item for item in candidates
        if not is_fresh(
            profiles.get(item["symbol"], {})
        )
    ]

    # Unseen first, then oldest attempted; no starvation from expired profiles.
    pending.sort(key=lambda x: (x["symbol"] in profiles, profiles.get(x["symbol"], {}).get("checked_at", "")))
    budget = CONFIG["profile_requests_per_run"]

    print(f"Profiles requiring refresh: {len(pending)}")
    print(f"Profile request budget: {budget}")

    for index, item in enumerate(
        pending[:budget], start=1
    ):

        symbol = item["symbol"]

        try:
            profile = get_company_profile(symbol)

            if profile:
                profile["status"] = "AVAILABLE"
                profile["last_valid_at"] = profile["checked_at"]
                profiles[symbol] = profile

                cap = profile["market_cap"] / 1e9

                print(
                    f"[{index}/{min(budget, len(pending))}] "
                    f"{symbol}: ${cap:.2f}B"
                )

            else:
                old = profiles.get(symbol, {})
                profiles[symbol] = {**old, "last_valid_at": old.get("last_valid_at", old.get("checked_at")) if old.get("market_cap") else None, "status": "UNAVAILABLE", "checked_at": datetime.now(timezone.utc).isoformat()}
                print(
                    f"[{index}] {symbol}: "
                    "Market cap unavailable"
                )

        except RuntimeError as exc:

            print(f"[WARNING] {symbol}: {exc}")

            if "429" in str(exc):
                print("Rate limit reached. Stopping refresh.")
                break

        save_profile_cache(profiles)

        time.sleep(1.2)

    save_profile_cache(profiles)

    universe = dict(sp500)

    for item in candidates:

        symbol = item["symbol"]
        profile = profiles.get(symbol, {})

        if not profile.get("market_cap"):
            continue
        # Retain last known eligible cap during refresh; label its age/status.
        if profile.get("market_cap", 0) < CONFIG[
            "minimum_market_cap"
        ]:
            continue

        universe[symbol] = {
            "symbol": symbol,
            "name": profile["name"],
            "sector": profile["sector"],
            "market_cap": profile["market_cap"],
            "profile_checked_at": profile.get("checked_at"),
            "profile_last_valid_at": profile.get("last_valid_at", profile.get("checked_at")),
            "profile_status": profile.get("status", "AVAILABLE"),
            "profile_stale": not is_fresh(profile) or profile.get("status") == "UNAVAILABLE",
            "source": "ADDITIONAL_LARGE_CAP",
            "reference_price": item["price"],
            "reference_volume": item["volume"],
            "dollar_volume": item["dollar_volume"]
        }

    unresolved = [
        item["symbol"] for item in candidates
        if not is_fresh(
            profiles.get(item["symbol"], {})
        )
    ]

    unavailable = [x["symbol"] for x in candidates if profiles.get(x["symbol"], {}).get("status") == "UNAVAILABLE"]
    result = {
        "generated_at": datetime.now(
            timezone.utc
        ).isoformat(),
        "market_reference_date": market_date,
        "sp500_count": len(sp500),
        "additional_count": len(universe) - len(sp500),
        "total_count": len(universe),
        "pending_profile_checks": len(unresolved),
        "additional_coverage_complete": not unresolved and not unavailable,
        "unavailable_profile_count": len(unavailable),
        "unavailable_profile_symbols": unavailable,
        "pending_symbols": unresolved,
        "stocks": sorted(
            universe.values(),
            key=lambda item: item["symbol"]
        )
    }

    output = DATA / "universe.json"

    output.write_text(
        json.dumps(result, indent=2),
        encoding="utf-8"
    )

    pd.DataFrame(result["stocks"]).to_csv(
        DATA / "universe.csv",
        index=False
    )

    print("\n" + "=" * 60)
    print("UNIVERSE SUMMARY")
    print("=" * 60)

    print(f"S&P 500: {result['sp500_count']}")
    print(f"Additional companies: {result['additional_count']}")
    print(f"Total securities: {result['total_count']}")
    print(f"Pending profiles: {len(unresolved)}")
    print(
        "Additional coverage complete: "
        f"{result['additional_coverage_complete']}"
    )

    print("\nSaved: data/universe.json")
    print("Saved: data/universe.csv")
    print("Saved: cache/company_profiles.json")

    return result


if __name__ == "__main__":
    build_universe()
