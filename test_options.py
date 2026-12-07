
import os
import json
import requests

from pathlib import Path
from datetime import datetime, timedelta, timezone
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent

load_dotenv(ROOT / ".env")

HEADERS = {
    "APCA-API-KEY-ID": os.getenv("ALPACA_API_KEY"),
    "APCA-API-SECRET-KEY": os.getenv(
        "ALPACA_SECRET_KEY"
    )
}

DATA_URL = "https://data.alpaca.markets"
PAPER_URL = "https://paper-api.alpaca.markets"

NOW = datetime.now(timezone.utc)
END = NOW - timedelta(minutes=20)
START = END - timedelta(days=7)

SYMBOLS = ["NVDA", "INSM"]

results = {}


def request(name, url, params=None):

    print(f"\nTesting: {name}")

    try:

        response = requests.get(
            url,
            headers=HEADERS,
            params=params,
            timeout=60
        )

        print(f"HTTP status: {response.status_code}")

        if response.status_code != 200:

            results[name] = {
                "status": response.status_code
            }

            return None

        data = response.json()

        results[name] = {
            "status": 200,
            "data": data
        }

        return data

    except requests.RequestException as exc:

        print(f"ERROR: {type(exc).__name__}")

        return None


for symbol in SYMBOLS:

    print("\n" + "=" * 65)
    print(f"OPTIONS INTELLIGENCE TEST - {symbol}")
    print("=" * 65)

    # ----------------------------------------------
    # 1. Options contract metadata
    # ----------------------------------------------

    contracts_data = request(
        f"{symbol}_contracts",
        f"{PAPER_URL}/v2/options/contracts",
        {
            "underlying_symbols": symbol,
            "status": "active",
            "expiration_date_gte":
                NOW.date().isoformat(),
            "expiration_date_lte": (
                NOW.date() + timedelta(days=60)
            ).isoformat(),
            "limit": 100
        }
    )

    if contracts_data:

        contracts = (
            contracts_data.get("option_contracts")
            or []
        )

        print(f"Contracts returned: {len(contracts)}")

        open_interest_available = sum(
            item.get("open_interest") is not None
            for item in contracts
        )

        print(
            "Open interest available: "
            f"{open_interest_available}"
        )

        if contracts:
            print("\nSample contract:")
            print(json.dumps(contracts[0], indent=2))

    # ----------------------------------------------
    # 2. Options chain and implied volatility
    # ----------------------------------------------

    chain = request(
        f"{symbol}_chain",
        (
            f"{DATA_URL}/v1beta1/options/"
            f"snapshots/{symbol}"
        ),
        {
            "feed": "indicative",
            "limit": 100,
            "expiration_date_gte":
                NOW.date().isoformat(),
            "expiration_date_lte": (
                NOW.date() + timedelta(days=60)
            ).isoformat()
        }
    )

    if not chain:
        continue

    snapshots = chain.get("snapshots") or {}

    print(f"Option snapshots: {len(snapshots)}")

    calls = {}
    puts = {}

    for contract, snapshot in snapshots.items():

        option_type = contract[-9:-8]

        if option_type == "C":
            calls[contract] = snapshot

        elif option_type == "P":
            puts[contract] = snapshot

    print(f"Call contracts: {len(calls)}")
    print(f"Put contracts: {len(puts)}")

    print(
        "Contracts with trade data: "
        f"{sum(bool(s.get('latestTrade')) for s in snapshots.values())}"
    )

    print(
        "Contracts with implied volatility: "
        f"{sum(s.get('impliedVolatility') is not None for s in snapshots.values())}"
    )

    if snapshots:

        contract = next(iter(snapshots))

        print("\nSample option snapshot:")
        print(f"Contract: {contract}")

        print(
            json.dumps(
                snapshots[contract],
                indent=2
            )
        )

    # Select contracts with recent reported trades.
    # This is a capability test, not a full-chain scan.

    def trade_timestamp(contract):

        trade = snapshots[contract].get(
            "latestTrade"
        ) or {}

        return trade.get("t") or ""

    selected_calls = sorted(
        calls,
        key=trade_timestamp,
        reverse=True
    )[:5]

    selected_puts = sorted(
        puts,
        key=trade_timestamp,
        reverse=True
    )[:5]

    selected = selected_calls + selected_puts

    if not selected:
        continue

    print(
        f"\nSelected sample contracts: {len(selected)}"
    )

    # ----------------------------------------------
    # 3. Historical options bars
    # ----------------------------------------------

    bars_data = request(
        f"{symbol}_historical_option_bars",
        f"{DATA_URL}/v1beta1/options/bars",
        {
            "symbols": ",".join(selected),
            "timeframe": "1Day",
            "start": START.isoformat(),
            "end": END.isoformat(),
            "limit": 10000
        }
    )

    if bars_data:

        bars = bars_data.get("bars") or {}

        print(
            f"Contracts with historical bars: "
            f"{len(bars)}"
        )

        print(
            f"Total historical bars: "
            f"{sum(len(v) for v in bars.values())}"
        )

        for contract, records in bars.items():

            if records:

                print(
                    f"{contract} | "
                    f"Bars: {len(records)} | "
                    f"Latest volume: "
                    f"{records[-1].get('v')}"
                )

        print(
            "Additional pages available: "
            f"{bool(bars_data.get('next_page_token'))}"
        )

    # ----------------------------------------------
    # 4. Individual options transactions
    # ----------------------------------------------

    trades_data = request(
        f"{symbol}_historical_option_trades",
        f"{DATA_URL}/v1beta1/options/trades",
        {
            "symbols": ",".join(selected),
            "start": (
                END - timedelta(days=2)
            ).isoformat(),
            "end": END.isoformat(),
            "limit": 10000
        }
    )

    if trades_data:

        trades = trades_data.get("trades") or {}

        large_transactions = []

        total_trades = 0

        for contract, records in trades.items():

            total_trades += len(records)

            for trade in records:

                price = trade.get("p") or 0
                size = trade.get("s") or 0

                # Estimated premium assumes a
                # standard 100-share multiplier.
                premium = price * size * 100

                large_transactions.append({
                    "contract": contract,
                    "type": (
                        "CALL"
                        if contract[-9:-8] == "C"
                        else "PUT"
                    ),
                    "price": price,
                    "contracts_traded": size,
                    "estimated_premium": premium,
                    "timestamp": trade.get("t")
                })

        large_transactions.sort(
            key=lambda x: x["estimated_premium"],
            reverse=True
        )

        print(
            f"\nIndividual trades returned: "
            f"{total_trades}"
        )

        print(
            "Additional trade pages available: "
            f"{bool(trades_data.get('next_page_token'))}"
        )

        print("\nLARGEST OBSERVED OPTIONS TRANSACTIONS")

        for trade in large_transactions[:10]:

            print(
                f"{trade['contract']} | "
                f"{trade['type']} | "
                f"{trade['contracts_traded']} contracts | "
                f"Estimated premium: "
                f"${trade['estimated_premium']:,.2f} | "
                f"{trade['timestamp']}"
            )

        print(
            "\nTransaction direction and "
            "buyer identity are unknown."
        )


# Save raw test responses for development.

output = ROOT / "data" / "options_api_test.json"

output.parent.mkdir(exist_ok=True)

output.write_text(
    json.dumps(results, indent=2),
    encoding="utf-8"
)

print("\n" + "=" * 65)
print("OPTIONS API TEST COMPLETED")
print("=" * 65)

print("Saved: data/options_api_test.json")
