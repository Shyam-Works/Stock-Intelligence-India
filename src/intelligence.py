
import os
import json
import time
import requests
import pandas as pd

from pathlib import Path
from datetime import datetime, timedelta, timezone
from .scan_window import window
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

load_dotenv(ROOT / ".env")

FINNHUB = "https://finnhub.io/api/v1"
MASSIVE = "https://api.massive.com"

FINNHUB_HEADERS = {
    "X-Finnhub-Token": os.getenv("FINNHUB_API_KEY")
}

MASSIVE_HEADERS = {
    "Authorization":
        f"Bearer {os.getenv('MASSIVE_API_KEY')}"
}

SEC_HEADERS = {
    "User-Agent": os.getenv("SEC_USER_AGENT"),
    "Accept-Encoding": "gzip, deflate"
}

NY = ZoneInfo("America/New_York")

NEWS_LOOKBACK_DAYS = 7
SEC_LOOKBACK_DAYS = 14

PRICE_DIFFERENCE_THRESHOLD = 1.0
RETURN_DIFFERENCE_THRESHOLD = 1.0

session = requests.Session()

CATALYST_KEYWORDS = {
    "EARNINGS": [
        "earnings", "quarterly results",
        "revenue", "profit", "guidance",
        "financial results"
    ],
    "EXECUTIVE_CHANGE": [
        "resigns", "resignation", "steps down",
        "chief executive", "new ceo",
        "ceo returns", "leadership change"
    ],
    "ANALYST_ACTIVITY": [
        "upgrade", "downgrade",
        "price target", "outperform",
        "overweight", "underweight"
    ],
    "ACQUISITION": [
        "acquisition", "acquire",
        "merger", "takeover"
    ],
    "REGULATORY": [
        "fda", "approval", "clinical trial",
        "phase 3", "regulatory",
        "investigation", "lawsuit"
    ],
    "BUSINESS_DEVELOPMENT": [
        "partnership", "contract",
        "agreement", "product launch",
        "new customer", "expansion"
    ],
    "CAPITAL_ACTIVITY": [
        "buyback", "repurchase",
        "dividend", "stock offering",
        "insider purchase", "insider buying"
    ],
    "MACRO_SECTOR": [
        "federal reserve", "interest rate",
        "tariff", "sector rally",
        "inflation", "export restrictions"
    ]
}


# ==================================================
# 1. SAFE API REQUESTS
# ==================================================

def get_json(url, headers=None, params=None, pace=1):

    for attempt in range(3):

        try:

            response = session.get(
                url,
                headers=headers,
                params=params,
                timeout=45
            )

            time.sleep(pace)

            if response.status_code == 200:
                return response.json(), None

            if response.status_code == 429:

                print("[WARNING] Rate limit reached")
                time.sleep(30 * (attempt + 1))
                continue

            if response.status_code >= 500:

                time.sleep(5 * (attempt + 1))
                continue

            return None, f"HTTP {response.status_code}"

        except (requests.RequestException, ValueError):

            time.sleep(3 * (attempt + 1))

    return None, "Request failed after retries"


def load_json(filename):

    return json.loads(
        (DATA / filename).read_text(
            encoding="utf-8"
        )
    )


# ==================================================
# 2. LOAD AUTOMATICALLY DISCOVERED CANDIDATES
# ==================================================

def load_candidates():

    options = load_json(
        "options_intelligence.json"
    )

    rolling = load_json("intraday_intelligence.json")
    from .ranking import intraday_events

    patterns = load_json(
        "pattern_signals.json"
    )

    anomaly_lookup = {
        item["symbol"]: {"alerts": [
            {"type": e["type"], "change_pct": e.get("change_pct"), "evidence": {"timestamp_utc": e.get("timestamp")}}
            for e in intraday_events(item)[1]]}
        for item in rolling["stocks"]
    }

    pattern_lookup = {
        item["symbol"]: item
        for item in patterns["stocks"]
    }

    candidates = []

    for item in options["stocks"]:

        symbol = item["symbol"]

        candidates.append({
            "symbol": symbol,
            "reasons": item.get("reasons", []),
            "pattern": pattern_lookup.get(
                symbol, {}
            ),
            "anomaly": anomaly_lookup.get(
                symbol, {}
            ),
            "options_status": item.get("status")
        })

    return candidates


# ==================================================
# 3. INDEPENDENT PRICE VERIFICATION
# ==================================================

def get_massive_market(date):

    url = (
        f"{MASSIVE}/v2/aggs/grouped/"
        f"locale/us/market/stocks/{date}"
    )

    data, error = get_json(
        url,
        MASSIVE_HEADERS,
        {
            "adjusted": "true",
            "include_otc": "false"
        },
        pace=13
    )

    if error:
        return {}, error

    rows = data.get("results") or []

    if not rows:
        return {}, "No grouped market records"

    return {
        item["T"]: item
        for item in rows
        if item.get("T")
    }, None


def load_price_verification():

    prices = pd.read_csv(
        DATA / "historical_prices.csv.gz"
    )

    quality = load_json(
        "market_data_quality.json"
    )

    completed_date = quality[
        "latest_completed_session"
    ]

    spy_dates = sorted(
        prices.loc[
            prices["symbol"] == "SPY",
            "date"
        ].unique()
    )

    spy_dates = [
        date for date in spy_dates
        if date <= completed_date
    ]

    if len(spy_dates) < 2:
        raise RuntimeError(
            "Insufficient benchmark history"
        )

    previous_date = spy_dates[-2]

    print("\nLoading Massive verification data...")
    print(f"Current session: {completed_date}")
    print(f"Previous session: {previous_date}")

    current, current_error = get_massive_market(
        completed_date
    )

    previous, previous_error = get_massive_market(
        previous_date
    )

    historical = {
        (row.symbol, row.date): row.close
        for row in prices.itertuples()
        if row.date in {
            completed_date, previous_date
        }
    }

    return {
        "completed_date": completed_date,
        "previous_date": previous_date,
        "current": current,
        "previous": previous,
        "historical": historical,
        "current_error": current_error,
        "previous_error": previous_error
    }


def verify_price(symbol, verification):

    date = verification["completed_date"]
    previous_date = verification["previous_date"]

    alpaca_close = verification[
        "historical"
    ].get((symbol, date))

    alpaca_previous = verification[
        "historical"
    ].get((symbol, previous_date))

    massive_close = verification[
        "current"
    ].get(symbol, {}).get("c")

    massive_previous = verification[
        "previous"
    ].get(symbol, {}).get("c")

    result = {
        "date": date,
        "previous_date": previous_date,
        "alpaca_close": alpaca_close,
        "massive_close": massive_close,
        "status": "UNAVAILABLE",
        "live_price_verified": False,
        "previous_close_check": {"date": previous_date, "status": "UNAVAILABLE"}
    }
    import math
    def valid_price(v):
        return isinstance(v, (int, float)) and math.isfinite(v) and v > 0
    if valid_price(alpaca_previous) and valid_price(massive_previous):
        diff = (alpaca_previous / massive_previous - 1) * 100
        result["previous_close_check"].update(
            status="PRICE_MISMATCH" if abs(diff) >= PRICE_DIFFERENCE_THRESHOLD else "SOURCE_AGREEMENT",
            alpaca_close=alpaca_previous, massive_close=massive_previous,
            price_difference_pct=round(diff, 4))
    # A same-day access denial is not a price mismatch, nor proof of a delay.
    if (verification.get("current_error") == "HTTP 403"
            and not verification.get("previous_error") and verification.get("previous")
            and date == window()[1].astimezone(NY).date().isoformat()):
        result["status"] = "PENDING_CURRENT_SESSION"
        result["reason"] = "Current-session independent data access denied (403); previous close check is historical only. Recheck later; live price remains unverified."
        return result

    if not all(valid_price(v) for v in [
        alpaca_close,
        alpaca_previous,
        massive_close,
        massive_previous
    ]):

        result["reason"] = (
            "Missing independent price records; current-day Massive data may be delayed. Do not infer agreement."
        )

        return result

    price_difference = (
        alpaca_close / massive_close - 1
    ) * 100

    alpaca_return = (
        alpaca_close / alpaca_previous - 1
    ) * 100

    massive_return = (
        massive_close / massive_previous - 1
    ) * 100

    return_difference = (
        alpaca_return - massive_return
    )

    mismatch = (
        abs(price_difference)
        >= PRICE_DIFFERENCE_THRESHOLD
        or abs(return_difference)
        >= RETURN_DIFFERENCE_THRESHOLD
    )

    result.update({
        "status": (
            "PRICE_MISMATCH"
            if mismatch
            else "SOURCE_AGREEMENT"
        ),
        "price_difference_pct": round(
            price_difference, 4
        ),
        "alpaca_return_pct": round(
            alpaca_return, 4
        ),
        "massive_return_pct": round(
            massive_return, 4
        ),
        "return_difference_percentage_points":
            round(return_difference, 4)
    })

    return result


# ==================================================
# 4. NEWS CLASSIFICATION
# ==================================================

def classify_news(headline, summary):

    text = (
        f"{headline} {summary}"
    ).lower()

    return [
        category
        for category, keywords
        in CATALYST_KEYWORDS.items()
        if any(
            keyword in text
            for keyword in keywords
        )
    ]


def normalize_news(records):

    articles = []
    seen_urls = set()
    seen_headlines = set()

    for item in records:

        headline = str(
            item.get("headline") or ""
        ).strip()

        summary = str(
            item.get("summary") or ""
        ).strip()

        url = item.get("url") or ""

        if not headline:
            continue

        normalized_headline = headline.casefold()

        if (
            normalized_headline in seen_headlines
            or (url and url in seen_urls)
        ):
            continue

        try:

            published = datetime.fromtimestamp(
                int(item.get("datetime")),
                tz=timezone.utc
            ).isoformat()

        except (TypeError, ValueError, OverflowError):

            published = None

        seen_headlines.add(normalized_headline)

        if url:
            seen_urls.add(url)

        articles.append({
            "headline": headline,
            "summary": summary[:800],
            "source": item.get("source"),
            "url": url,
            "published_at": published,
            "potential_categories":
                classify_news(headline, summary)
        })

    articles.sort(
        key=lambda x: x["published_at"] or "",
        reverse=True
    )

    return articles


# ==================================================
# 5. COMPANY AND MARKET NEWS
# ==================================================

def mark_news_window(articles):
    start, end = window()
    output = []
    for a in articles:
        try: published = datetime.fromisoformat(a['published_at'])
        except (TypeError, ValueError, KeyError): continue
        if published > end: continue
        output.append({**a, 'research_window': 'LAST_24H' if published >= start else 'BACKGROUND'})
    return output


def get_company_news(symbol, today):

    start = today - timedelta(
        days=NEWS_LOOKBACK_DAYS
    )

    records, error = get_json(
        f"{FINNHUB}/company-news",
        FINNHUB_HEADERS,
        {
            "symbol": symbol,
            "from": start.isoformat(),
            "to": today.isoformat()
        },
        pace=1.2
    )

    if error:

        return {
            "status": "ERROR",
            "error": error,
            "articles": []
        }

    if not isinstance(records, list):

        return {
            "status": "INVALID_RESPONSE",
            "articles": []
        }

    articles = mark_news_window(normalize_news(records))

    return {
        "status": (
            "AVAILABLE"
            if articles else "NO_NEWS_RETURNED"
        ),
        "raw_article_count": len(records),
        "unique_article_count": len(articles),
        "articles": articles
    }


def get_general_news():

    records, error = get_json(
        f"{FINNHUB}/news",
        FINNHUB_HEADERS,
        {"category": "general"},
        pace=1.2
    )

    if error or not isinstance(records, list):

        return {
            "status": "UNAVAILABLE",
            "error": error,
            "articles": []
        }

    articles = mark_news_window(normalize_news(records))

    return {
        "status": "AVAILABLE" if articles else "EMPTY",
        "articles": articles
    }


# ==================================================
# 6. SEC COMPANY IDENTIFICATION
# ==================================================

def load_sec_tickers():

    records, error = get_json(
        "https://www.sec.gov/files/company_tickers.json",
        SEC_HEADERS,
        pace=0.3
    )

    if error or not isinstance(records, dict):

        print("[WARNING] SEC ticker mapping unavailable")

        return {}

    return {
        item["ticker"].replace(".", "-"): {
            "cik": str(item["cik_str"]).zfill(10),
            "company_name": item.get("title")
        }
        for item in records.values()
        if item.get("ticker")
        and item.get("cik_str")
    }


# ==================================================
# 7. RECENT SEC FILINGS
# ==================================================

def get_sec_filings(symbol, mapping, today):

    company = mapping.get(
        symbol.replace(".", "-")
    )

    if not company:

        return {
            "status": "CIK_NOT_FOUND",
            "filings": []
        }

    cik = company["cik"]

    records, error = get_json(
        f"https://data.sec.gov/submissions/CIK{cik}.json",
        SEC_HEADERS,
        pace=0.3
    )

    if error:

        return {
            "status": "ERROR",
            "error": error,
            "filings": []
        }

    recent = (
        records.get("filings", {})
        .get("recent", {})
    )

    cutoff = (
        today - timedelta(
            days=SEC_LOOKBACK_DAYS
        )
    ).isoformat()

    important_forms = {
        "8-K", "8-K/A",
        "10-K", "10-Q",
        "6-K", "20-F",
        "4", "4/A",
        "SC 13D", "SC 13D/A",
        "SC 13G", "SC 13G/A",
        "SCHEDULE 13D", "SCHEDULE 13D/A",
        "SCHEDULE 13G", "SCHEDULE 13G/A"
    }

    filings = []

    def value(field, index):

        entries = recent.get(field) or []

        return (
            entries[index]
            if index < len(entries)
            else None
        )

    for index, form in enumerate(
        recent.get("form", [])
    ):

        filing_date = value(
            "filingDate", index
        )

        if (
            not filing_date
            or filing_date < cutoff
            or form not in important_forms
        ):
            continue

        accession = value(
            "accessionNumber", index
        )

        document = value(
            "primaryDocument", index
        )

        url = None

        if accession and document:

            accession_clean = accession.replace(
                "-", ""
            )

            url = (
                "https://www.sec.gov/Archives/"
                f"edgar/data/{int(cik)}/"
                f"{accession_clean}/{document}"
            )

        filings.append({
            "form": form,
            "filing_date": filing_date,
            "report_date": value(
                "reportDate", index
            ),
            "acceptance_timestamp": value(
                "acceptanceDateTime", index
            ),
            "items": value("items", index),
            "description": value(
                "primaryDocDescription", index
            ),
            "accession_number": accession,
            "url": url
        })

    return {
        "status": (
            "AVAILABLE"
            if filings else "NO_RECENT_FILINGS"
        ),
        "company_name": company["company_name"],
        "cik": cik,
        "filings": filings
    }


# ==================================================
# 8. CATALYST TIMELINE
# ==================================================

def build_timeline(candidate, news):

    events = []

    for alert in candidate["anomaly"].get(
        "alerts", []
    ):

        evidence = alert.get("evidence") or {}

        trade_time = evidence.get(
            "timestamp_utc"
        )

        if not trade_time:
            continue

        event_time = pd.to_datetime(
            trade_time,
            utc=True,
            errors="coerce"
        )

        if pd.isna(event_time):
            continue

        before = []
        after = []

        for article in news["articles"]:

            published = pd.to_datetime(
                article["published_at"],
                utc=True,
                errors="coerce"
            )

            if pd.isna(published):
                continue

            difference = (
                published - event_time
            ).total_seconds() / 3600

            entry = {
                "headline": article["headline"],
                "url": article["url"],
                "published_at":
                    article["published_at"],
                "hours_relative_to_observation":
                    round(difference, 2),
                "potential_categories":
                    article["potential_categories"]
            }

            if -48 <= difference <= 0:

                before.append(entry)

            elif 0 < difference <= 48:

                after.append(entry)

        events.append({
            "event_type": alert["type"],
            "observed_at": trade_time,
            "change_pct": alert.get("change_pct"),
            "news_before_observation": before,
            "news_after_observation": after,
            "interpretation": (
                "Timing association only. "
                "The trade timestamp is an "
                "observation time, not necessarily "
                "the start of the price movement."
            )
        })

    return events


# ==================================================
# 9. MAIN INTELLIGENCE ENGINE
# ==================================================

def run_intelligence_engine():

    print("=" * 65)
    print("STOCK INTELLIGENCE - NEWS AND CATALYSTS")
    print("=" * 65)

    now = datetime.now(timezone.utc)
    window_start, window_end = window()
    today = window_end.astimezone(NY).date()

    candidates = load_candidates()

    print(f"\nResearch candidates: {len(candidates)}")

    verification = load_price_verification()

    sec_mapping = load_sec_tickers()

    general_news = get_general_news()

    results = []

    for index, candidate in enumerate(
        candidates, start=1
    ):

        symbol = candidate["symbol"]

        print(
            f"\n[{index}/{len(candidates)}] "
            f"Researching {symbol}"
        )

        price_check = verify_price(
            symbol, verification
        )

        news = get_company_news(
            symbol, today
        )

        sec = get_sec_filings(
            symbol, sec_mapping, today
        )

        timeline = build_timeline(
            candidate, news
        )

        result = {
            "symbol": symbol,
            "research_reasons":
                candidate["reasons"],
            "price_verification": price_check,
            "news": news,
            "sec": sec,
            "catalyst_timeline": timeline,
            "catalyst_status": "UNCONFIRMED"
        }

        results.append(result)

        print(
            "Price verification:",
            price_check["status"]
        )

        print(
            "Unique news articles:",
            len(news["articles"])
        )

        print(
            "Recent SEC filings:",
            len(sec["filings"])
        )

        print("Catalyst: REQUIRES RESEARCH")

        if news["articles"]:

            print("Latest headline:")

            print(
                news["articles"][0]["headline"]
            )

        output = {
            "generated_at": now.isoformat(),
            "window_start": window_start.isoformat(),
            "window_end": window_end.isoformat(),
            "completed_market_session":
                verification["completed_date"],
            "candidate_count": len(candidates),
            "processed_count": len(results),
            "scan_complete":
                len(results) == len(candidates),
            "verification_errors": {
                "current":
                    verification["current_error"],
                "previous":
                    verification["previous_error"]
            },
            "general_market_news": general_news,
            "stocks": results
        }

        destination = DATA / "company_intelligence.json"

        temporary = destination.with_suffix(".tmp")

        temporary.write_text(
            json.dumps(
                output,
                indent=2,
                allow_nan=False
            ),
            encoding="utf-8"
        )

        temporary.replace(destination)

    print("\n" + "=" * 65)
    print("NEWS AND CATALYST INTELLIGENCE SUMMARY")
    print("=" * 65)

    print("Stocks researched:", len(results))

    print(
        "Total company news articles:",
        sum(
            len(item["news"]["articles"])
            for item in results
        )
    )

    print(
        "Total recent SEC filings:",
        sum(
            len(item["sec"]["filings"])
            for item in results
        )
    )

    print(
        "Market news articles:",
        len(general_news["articles"])
    )

    for status in [
        "SOURCE_AGREEMENT",
        "PRICE_MISMATCH",
        "PENDING_CURRENT_SESSION",
        "UNAVAILABLE"
    ]:

        count = sum(
            item["price_verification"]["status"]
            == status
            for item in results
        )

        print(f"{status}: {count}")

    print("\nPRICE VERIFICATION WARNINGS")

    for item in results:

        check = item["price_verification"]

        if check["status"] == "PRICE_MISMATCH":

            print(
                f"{item['symbol']} | "
                f"Alpaca return: "
                f"{check['alpaca_return_pct']:+.2f}% | "
                f"Massive return: "
                f"{check['massive_return_pct']:+.2f}%"
            )

        elif check["status"] == "PENDING_CURRENT_SESSION":
            print(f"{item['symbol']} | Current session pending; previous close: {check['previous_close_check']['status']} ({check['previous_close_check']['date']})")
        elif check["status"] == "UNAVAILABLE":

            print(
                f"{item['symbol']} | "
                "Independent verification unavailable"
            )

    print("\nSaved: data/company_intelligence.json")

    print(
        "\nNews categories and filing timestamps "
        "are research evidence, not confirmed catalysts."
    )

    return results


if __name__ == "__main__":
    run_intelligence_engine()
