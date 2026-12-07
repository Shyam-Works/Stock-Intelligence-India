
import os
import time
import requests

from datetime import datetime, timedelta, timezone
from dotenv import load_dotenv

load_dotenv()

SYMBOL = "NVDA"
CIK = "0001045810"

ALPACA_KEY = os.getenv("ALPACA_API_KEY")
ALPACA_SECRET = os.getenv("ALPACA_SECRET_KEY")
FINNHUB_KEY = os.getenv("FINNHUB_API_KEY")
MASSIVE_KEY = os.getenv("MASSIVE_API_KEY")
SEC_USER_AGENT = os.getenv("SEC_USER_AGENT")

NOW = datetime.now(timezone.utc)
TODAY = NOW.date()
START = TODAY - timedelta(days=400)
END = NOW - timedelta(minutes=20)
PAST_DAY = TODAY - timedelta(days=7)

results = []

alpaca_headers = {
    "APCA-API-KEY-ID": ALPACA_KEY,
    "APCA-API-SECRET-KEY": ALPACA_SECRET
}

finnhub_headers = {
    "X-Finnhub-Token": FINNHUB_KEY
}

massive_headers = {
    "Authorization": f"Bearer {MASSIVE_KEY}"
}

sec_headers = {
    "User-Agent": SEC_USER_AGENT,
    "Accept-Encoding": "gzip, deflate"
}


def section(name):
    print("\n" + "=" * 65)
    print(name)
    print("=" * 65)


def test(name, url, headers=None, params=None, inspect=None):

    print(f"\nTesting: {name}")

    try:
        response = requests.get(
            url,
            headers=headers,
            params=params,
            timeout=30
        )

        status = response.status_code

        if status == 200:
            data = response.json()

            print("HTTP Status: 200")

            if inspect:
                details = inspect(data)
            else:
                details = (
                    f"Returned {len(data)} items or fields"
                )

            empty = (
                not data
                or (
                    isinstance(data, dict)
                    and data.get("resultsCount") == 0
                )
            )

            outcome = "EMPTY" if empty else "PASS"

            print(f"[{outcome}] {details}")

        else:
            outcome = "RESTRICTED" if status in (
                401, 403
            ) else "ERROR"

            details = f"HTTP {status}"

            # Avoid printing credentials or full request URLs.
            print(f"[{outcome}] {details}")

        results.append((name, outcome, details))

    except Exception as exc:
        print(f"[ERROR] {type(exc).__name__}")

        results.append((
            name,
            "ERROR",
            type(exc).__name__
        ))


def inspect_bars(data):
    bars = data.get("bars") or []

    if isinstance(bars, dict):
        bars = bars.get(SYMBOL, [])

    if not bars:
        return "No bars returned"

    latest = bars[-1]

    return (
        f"Bars: {len(bars)} | "
        f"Latest close: {latest.get('c')} | "
        f"Volume: {latest.get('v')} | "
        f"Timestamp: {latest.get('t')}"
    )


def inspect_snapshot(data):
    snapshot = data.get(SYMBOL, data)

    trade = snapshot.get("latestTrade") or {}
    daily = snapshot.get("dailyBar") or {}

    return (
        f"Price: {trade.get('p')} | "
        f"Volume: {daily.get('v')} | "
        f"Timestamp: {trade.get('t')}"
    )


# --------------------------------------------------
# 1. Validate environment configuration
# --------------------------------------------------

section("ENVIRONMENT CONFIGURATION")

required = {
    "ALPACA_API_KEY": ALPACA_KEY,
    "ALPACA_SECRET_KEY": ALPACA_SECRET,
    "FINNHUB_API_KEY": FINNHUB_KEY,
    "MASSIVE_API_KEY": MASSIVE_KEY,
    "SEC_USER_AGENT": SEC_USER_AGENT
}

missing = []

for name, value in required.items():
    if value:
        print(f"[OK] {name}")
    else:
        print(f"[MISSING] {name}")
        missing.append(name)

if missing:
    print("\nUpdate your .env file before continuing.")
    raise SystemExit(1)


# --------------------------------------------------
# 2. Alpaca
# --------------------------------------------------

section("ALPACA MARKET DATA")

ALPACA = "https://data.alpaca.markets"

for feed in ["iex", "sip"]:

    test(
        f"Alpaca historical daily bars - {feed}",
        f"{ALPACA}/v2/stocks/{SYMBOL}/bars",
        alpaca_headers,
        {
            "timeframe": "1Day",
            "start": START.isoformat(),
            "end": END.isoformat(),
            "adjustment": "split",
            "feed": feed,
            "limit": 1000
        },
        inspect_bars
    )

for feed in ["iex", "sip", "delayed_sip",
             "boats", "overnight"]:

    test(
        f"Alpaca snapshot - {feed}",
        f"{ALPACA}/v2/stocks/{SYMBOL}/snapshot",
        alpaca_headers,
        {"feed": feed},
        inspect_snapshot
    )

for feed in ["boats", "overnight"]:

    test(
        f"Alpaca overnight historical bars - {feed}",
        f"{ALPACA}/v2/stocks/{SYMBOL}/bars",
        alpaca_headers,
        {
            "timeframe": "1Hour",
            "start": PAST_DAY.isoformat(),
            "end": END.isoformat(),
            "feed": feed,
            "limit": 1000
        },
        inspect_bars
    )

test(
    "Alpaca options chain - indicative",
    f"{ALPACA}/v1beta1/options/snapshots/{SYMBOL}",
    alpaca_headers,
    {
        "feed": "indicative",
        "limit": 20
    },
    lambda d: (
        f"Option contracts: "
        f"{len(d.get('snapshots') or {})}"
    )
)


# --------------------------------------------------
# 3. Finnhub
# --------------------------------------------------

section("FINNHUB MARKET INTELLIGENCE")

FINNHUB = "https://finnhub.io/api/v1"

finnhub_tests = [
    (
        "Company profile",
        "/stock/profile2",
        {"symbol": SYMBOL}
    ),
    (
        "Stock quote",
        "/quote",
        {"symbol": SYMBOL}
    ),
    (
        "Company news",
        "/company-news",
        {
            "symbol": SYMBOL,
            "from": PAST_DAY.isoformat(),
            "to": TODAY.isoformat()
        }
    ),
    (
        "Basic financial metrics",
        "/stock/metric",
        {
            "symbol": SYMBOL,
            "metric": "all"
        }
    ),
    (
        "Insider transactions",
        "/stock/insider-transactions",
        {
            "symbol": SYMBOL,
            "from": (
                TODAY - timedelta(days=90)
            ).isoformat(),
            "to": TODAY.isoformat()
        }
    ),
    (
        "Insider sentiment",
        "/stock/insider-sentiment",
        {
            "symbol": SYMBOL,
            "from": (
                TODAY - timedelta(days=180)
            ).isoformat(),
            "to": TODAY.isoformat()
        }
    ),
    (
        "Analyst recommendations",
        "/stock/recommendation",
        {"symbol": SYMBOL}
    ),
    (
        "Earnings calendar",
        "/calendar/earnings",
        {
            "symbol": SYMBOL,
            "from": PAST_DAY.isoformat(),
            "to": (
                TODAY + timedelta(days=90)
            ).isoformat()
        }
    ),
    (
        "Institutional ownership",
        "/stock/ownership",
        {"symbol": SYMBOL}
    ),
    (
        "US stock universe",
        "/stock/symbol",
        {"exchange": "US"}
    )
]

for name, path, params in finnhub_tests:
    test(
        f"Finnhub {name}",
        FINNHUB + path,
        finnhub_headers,
        params
    )

    time.sleep(1.1)


# --------------------------------------------------
# 4. Massive
# --------------------------------------------------

section("MASSIVE MARKET DATA")

MASSIVE = "https://api.massive.com"

massive_tests = [
    (
        "Historical daily prices",
        f"/v2/aggs/ticker/{SYMBOL}/range/1/day/"
        f"{START.isoformat()}/{TODAY.isoformat()}",
        {"adjusted": "true", "limit": 5000}
    ),
    (
        "Company details and market cap",
        f"/v3/reference/tickers/{SYMBOL}",
        {}
    ),
    (
        "Market-wide daily data",
        f"/v2/aggs/grouped/locale/us/market/stocks/"
        f"{PAST_DAY.isoformat()}",
        {"adjusted": "true"}
    ),
    (
        "Stock snapshot",
        f"/v2/snapshot/locale/us/markets/stocks/"
        f"tickers/{SYMBOL}",
        {}
    ),
    (
        "Options chain snapshot",
        f"/v3/snapshot/options/{SYMBOL}",
        {"limit": 10}
    )
]

for index, (name, path, params) in enumerate(
    massive_tests
):
    test(
        f"Massive {name}",
        MASSIVE + path,
        massive_headers,
        params
    )

    # Respect the free API request allowance.
    if index < len(massive_tests) - 1:
        time.sleep(13)


# --------------------------------------------------
# 5. SEC EDGAR
# --------------------------------------------------

section("SEC EDGAR PUBLIC FILINGS")


def inspect_filings(data):
    recent = data.get(
        "filings", {}
    ).get("recent", {})

    forms = recent.get("form", [])

    return (
        f"Company: {data.get('name')} | "
        f"Filings: {len(forms)} | "
        f"Form 4: {forms.count('4')} | "
        f"8-K: {forms.count('8-K')} | "
        f"10-K: {forms.count('10-K')} | "
        f"10-Q: {forms.count('10-Q')}"
    )


test(
    "SEC company submissions and filings",
    f"https://data.sec.gov/submissions/CIK{CIK}.json",
    sec_headers,
    inspect=inspect_filings
)

time.sleep(0.3)

test(
    "SEC company financial statements",
    "https://data.sec.gov/api/xbrl/companyfacts/"
    f"CIK{CIK}.json",
    sec_headers,
    inspect=lambda d: (
        f"Company: {d.get('entityName')} | "
        f"Financial metrics: "
        f"{len(d.get('facts', {}).get('us-gaap', {}))}"
    )
)

time.sleep(0.3)

test(
    "SEC company ticker directory",
    "https://www.sec.gov/files/company_tickers.json",
    sec_headers
)


# --------------------------------------------------
# 6. Final report
# --------------------------------------------------

section("API CAPABILITY REPORT")

for name, status, details in results:
    print(f"[{status:10}] {name}")
    print(f"             {details}")

print("\n" + "-" * 65)

for status in ["PASS", "EMPTY", "RESTRICTED", "ERROR"]:
    count = sum(
        1 for _, result, _ in results
        if result == status
    )
    print(f"{status}: {count}")

print(f"TOTAL TESTS: {len(results)}")

print("\nAPI capability testing completed.")
