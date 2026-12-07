
import json
from pathlib import Path

data = json.loads(
    Path("data/options_api_test.json")
    .read_text(encoding="utf-8")
)

for symbol in ["NVDA", "INSM"]:

    print("\n" + "=" * 65)
    print(f"OPTIONS CAPABILITY SUMMARY - {symbol}")
    print("=" * 65)

    def get_result(suffix):

        result = data.get(
            f"{symbol}_{suffix}", {}
        )

        print(
            f"{suffix} HTTP status: "
            f"{result.get('status', 'NOT TESTED')}"
        )

        return result.get("data") or {}

    # Contract metadata
    metadata = get_result("contracts")
    contracts = metadata.get(
        "option_contracts"
    ) or []

    print(f"Contracts returned: {len(contracts)}")

    for field in [
        "open_interest",
        "open_interest_date",
        "size",
        "strike_price",
        "expiration_date",
        "close_price"
    ]:

        count = sum(
            c.get(field) is not None
            for c in contracts
        )

        print(f"Contracts with {field}: {count}")

    print(
        "Additional contract pages:",
        bool(metadata.get("next_page_token"))
    )

    # Option chain
    chain = get_result("chain")
    snapshots = chain.get("snapshots") or {}

    print(f"Snapshots: {len(snapshots)}")

    for field in [
        "latestTrade",
        "latestQuote",
        "impliedVolatility",
        "greeks"
    ]:

        count = sum(
            s.get(field) is not None
            for s in snapshots.values()
        )

        print(f"Snapshots with {field}: {count}")

    print(
        "Additional chain pages:",
        bool(chain.get("next_page_token"))
    )

    # Historical bars
    bars_data = get_result(
        "historical_option_bars"
    )

    bars = bars_data.get("bars") or {}

    print(f"Contracts with bars: {len(bars)}")

    print(
        "Total historical bars:",
        sum(len(v) for v in bars.values())
    )

    for contract, records in bars.items():

        print(
            f"{contract}: "
            f"{len(records)} daily bars"
        )

    # Historical trades
    trades_data = get_result(
        "historical_option_trades"
    )

    trades = trades_data.get("trades") or {}

    print(
        "Total individual trades:",
        sum(len(v) for v in trades.values())
    )

    print(
        "Additional trade pages:",
        bool(trades_data.get("next_page_token"))
    )

print("\nInspection completed.")
print("No additional API requests were made.")
