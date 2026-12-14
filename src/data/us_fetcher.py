"""US stock market (S&P 500 + Nasdaq 100) free public data fetcher."""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from io import StringIO
from typing import Any

import pandas as pd
import requests
import yfinance as yf

from .cache_db import MarketCacheDB

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}

# Built-in fallback core US large-caps in case Wikipedia table layout changes or is blocked
FALLBACK_US_CORE = [
    ("AAPL", "Apple Inc.", "Information Technology", "Technology Hardware, Storage & Peripherals"),
    ("MSFT", "Microsoft", "Information Technology", "Systems Software"),
    ("NVDA", "Nvidia", "Information Technology", "Semiconductors"),
    ("GOOGL", "Alphabet Inc. (Class A)", "Communication Services", "Interactive Media & Services"),
    ("AMZN", "Amazon", "Consumer Discretionary", "Broadline Retail"),
    ("META", "Meta Platforms", "Communication Services", "Interactive Media & Services"),
    ("TSLA", "Tesla, Inc.", "Consumer Discretionary", "Automobile Manufacturers"),
    ("AVGO", "Broadcom", "Information Technology", "Semiconductors"),
    ("BRK-B", "Berkshire Hathaway", "Financials", "Multi-Sector Holdings"),
    ("JPM", "JPMorgan Chase", "Financials", "Diversified Banks"),
    ("LLY", "Eli Lilly", "Health Care", "Pharmaceuticals"),
    ("UNH", "UnitedHealth Group", "Health Care", "Managed Health Care"),
    ("XOM", "ExxonMobil", "Energy", "Integrated Oil & Gas"),
    ("CVX", "Chevron", "Energy", "Integrated Oil & Gas"),
    ("ORCL", "Oracle", "Information Technology", "Application Software"),
    ("MU", "Micron Technology", "Information Technology", "Semiconductors"),
    ("AMD", "AMD", "Information Technology", "Semiconductors"),
    ("PLTR", "Palantir Technologies", "Information Technology", "Application Software"),
    ("CRWD", "CrowdStrike", "Information Technology", "Systems Software"),
    ("PANW", "Palo Alto Networks", "Information Technology", "Systems Software"),
    ("LMT", "Lockheed Martin", "Industrials", "Aerospace & Defense"),
    ("RTX", "RTX Corporation", "Industrials", "Aerospace & Defense"),
    ("NOC", "Northrop Grumman", "Industrials", "Aerospace & Defense"),
    ("GE", "GE Aerospace", "Industrials", "Aerospace & Defense"),
    ("ISRG", "Intuitive Surgical", "Health Care", "Health Care Equipment"),
    ("ETN", "Eaton", "Industrials", "Electrical Components & Equipment"),
    ("ANET", "Arista Networks", "Information Technology", "Communications Equipment"),
    ("COST", "Costco", "Consumer Staples", "Consumer Staples Merchandise Retail"),
    ("WMT", "Walmart", "Consumer Staples", "Consumer Staples Merchandise Retail"),
    ("V", "Visa", "Financials", "Transaction & Payment Processing Services"),
]


def _fetch_wiki_tables(url: str) -> list[pd.DataFrame]:
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        return pd.read_html(StringIO(resp.text))
    except Exception as exc:
        logger.warning("Failed to fetch Wikipedia table %s: %s", url, exc)
        return []


def fetch_us_universe(
    db: MarketCacheDB,
    include_sp500: bool = True,
    include_nasdaq100: bool = True,
    ttl_days: int = 7,
    extra_tickers: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Fetch and cache S&P 500 + Nasdaq 100 constituents with GICS sectors."""
    extra_tickers = {t.strip().upper().replace(".", "-") for t in (extra_tickers or set()) if t}
    _, updated_at = db.get_meta("us_universe_updated")
    cached = db.get_universe("US")

    need_refresh = True
    if cached and len(cached) >= 400 and updated_at is not None:
        if datetime.now(timezone.utc) - updated_at < timedelta(days=ttl_days):
            need_refresh = False

    by_ticker: dict[str, dict[str, Any]] = {}
    if not need_refresh:
        for row in cached:
            by_ticker[row["ticker"]] = row
    else:
        if include_sp500:
            tables = _fetch_wiki_tables("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies")
            for tbl in tables:
                cols = {str(c).strip().lower(): c for c in tbl.columns}
                if "symbol" in cols and "security" in cols:
                    sym_col = cols["symbol"]
                    name_col = cols["security"]
                    sec_col = cols.get("gics sector")
                    sub_col = cols.get("gics sub-industry")
                    for _, row in tbl.iterrows():
                        t = str(row[sym_col]).strip().upper().replace(".", "-")
                        if not t or t == "NAN":
                            continue
                        by_ticker[t] = {
                            "ticker": t,
                            "market": "US",
                            "code": t,
                            "name": str(row[name_col]).strip(),
                            "sector": str(row[sec_col]).strip() if sec_col else "",
                            "sub_industry": str(row[sub_col]).strip() if sub_col else "",
                            "exchange": "SP500",
                            "turnover": 1.0,
                        }
                    break

        if include_nasdaq100:
            tables = _fetch_wiki_tables("https://en.wikipedia.org/wiki/Nasdaq-100")
            for tbl in tables:
                cols = {str(c).strip().lower(): c for c in tbl.columns}
                sym_col = cols.get("ticker") or cols.get("symbol")
                name_col = cols.get("company") or cols.get("security")
                if sym_col and name_col and len(tbl) >= 80:
                    sec_col = cols.get("icb industry") or cols.get("gics sector")
                    sub_col = cols.get("icb subsector") or cols.get("gics sub-industry")
                    for _, row in tbl.iterrows():
                        t = str(row[sym_col]).strip().upper().replace(".", "-")
                        if not t or t == "NAN":
                            continue
                        if t in by_ticker:
                            by_ticker[t]["exchange"] = "SP500+NDX100"
                        else:
                            by_ticker[t] = {
                                "ticker": t,
                                "market": "US",
                                "code": t,
                                "name": str(row[name_col]).strip(),
                                "sector": str(row[sec_col]).strip() if sec_col else "",
                                "sub_industry": str(row[sub_col]).strip() if sub_col else "",
                                "exchange": "NDX100",
                                "turnover": 1.0,
                            }
                    break

        if not by_ticker:
            if cached:
                for row in cached:
                    by_ticker[row["ticker"]] = row
            else:
                for t, name, sec, sub in FALLBACK_US_CORE:
                    by_ticker[t] = {
                        "ticker": t,
                        "market": "US",
                        "code": t,
                        "name": name,
                        "sector": sec,
                        "sub_industry": sub,
                        "exchange": "US_CORE",
                        "turnover": 1.0,
                    }
        else:
            db.upsert_universe(by_ticker.values())
            db.set_meta("us_universe_updated", str(len(by_ticker)))

    # Inject watchlist & briefing-mentioned tickers
    extra_rows = []
    for t in extra_tickers:
        if t not in by_ticker:
            item = {
                "ticker": t,
                "market": "US",
                "code": t,
                "name": t,
                "sector": "",
                "sub_industry": "",
                "exchange": "CUSTOM",
                "turnover": 1.0,
            }
            by_ticker[t] = item
            extra_rows.append(item)
    if extra_rows:
        db.upsert_universe(extra_rows)

    logger.info("US universe ready: %d stocks", len(by_ticker))
    return list(by_ticker.values())


def _fetch_single_us_fundamental(ticker: str) -> tuple[str, dict[str, Any] | None]:
    try:
        tk = yf.Ticker(ticker)
        info = tk.info or {}
        if not info or (info.get("regularMarketPrice") is None and info.get("currentPrice") is None and info.get("trailingPE") is None):
            return ticker, None

        def _pct(v: Any) -> float | None:
            if v is None:
                return None
            try:
                return round(float(v) * 100.0, 2)
            except (TypeError, ValueError):
                return None

        def _num(v: Any) -> float | None:
            if v is None:
                return None
            try:
                return round(float(v), 4)
            except (TypeError, ValueError):
                return None

        # Best-effort insider transactions summary (net buy vs sell over recent records)
        insider_net_buys = 0
        try:
            ins_df = tk.insider_transactions
            if ins_df is not None and not ins_df.empty:
                recent = ins_df.head(15)
                text_col = next((c for c in recent.columns if "text" in str(c).lower() or "transaction" in str(c).lower()), None)
                if text_col:
                    for txt in recent[text_col].astype(str):
                        low = txt.lower()
                        if "purchase" in low or "buy" in low:
                            insider_net_buys += 1
                        elif "sale" in low or "sell" in low:
                            insider_net_buys -= 1
        except Exception:
            pass

        mcap = _num(info.get("marketCap"))
        fcf = _num(info.get("freeCashflow"))
        fcf_yield = round((fcf / mcap) * 100.0, 2) if (fcf is not None and mcap and mcap > 0) else None
        cur_price = _num(info.get("currentPrice") or info.get("regularMarketPrice"))
        target_mean = _num(info.get("targetMeanPrice"))
        target_upside = (
            round(((target_mean - cur_price) / cur_price) * 100.0, 2)
            if (cur_price and cur_price > 0 and target_mean)
            else None
        )

        payload = {
            "market": "US",
            "name": info.get("shortName") or info.get("longName") or ticker,
            "sector": info.get("sector") or "",
            "industry": info.get("industry") or "",
            "market_cap": mcap,
            "pe": _num(info.get("trailingPE")),
            "forward_pe": _num(info.get("forwardPE")),
            "pb": _num(info.get("priceToBook")),
            "peg": _num(info.get("trailingPegRatio") or info.get("pegRatio")),
            "eps": _num(info.get("trailingEps")),
            "forward_eps": _num(info.get("forwardEps")),
            "roe": _pct(info.get("returnOnEquity")),
            "gross_margin": _pct(info.get("grossMargins")),
            "operating_margin": _pct(info.get("operatingMargins")),
            "profit_margin": _pct(info.get("profitMargins")),
            "rev_yoy": _pct(info.get("revenueGrowth")),
            "earnings_growth": _pct(info.get("earningsGrowth")),
            "debt_to_equity": _num(info.get("debtToEquity")),
            "free_cashflow": fcf,
            "fcf_yield": fcf_yield,
            "dividend_yield": _pct(info.get("dividendYield")) if (info.get("dividendYield") or 0) < 1 else _num(info.get("dividendYield")),
            # US chip/positioning proxies
            "inst_ownership_pct": _pct(info.get("heldPercentInstitutions")),
            "insider_ownership_pct": _pct(info.get("heldPercentInsiders")),
            "short_pct_float": _pct(info.get("shortPercentOfFloat")),
            "short_ratio": _num(info.get("shortRatio")),
            "recommendation_mean": _num(info.get("recommendationMean")),  # 1=Strong Buy .. 5=Sell
            "analyst_count": info.get("numberOfAnalystOpinions"),
            "target_upside_pct": target_upside,
            "insider_net_buys": insider_net_buys,
        }
        return ticker, payload
    except Exception as exc:
        logger.debug("US fundamental fetch failed for %s: %s", ticker, exc)
        return ticker, None


def fetch_us_fundamentals_batch(
    db: MarketCacheDB,
    tickers: list[str],
    ttl_days: int = 7,
    max_workers: int = 8,
) -> dict[str, dict[str, Any]]:
    """Fetch US fundamentals + institutional/short/insider chips with 7-day SQLite cache."""
    unique_tickers = list(dict.fromkeys(tickers))
    cached = db.get_fundamentals(unique_tickers, max_age_days=ttl_days)
    missing = [t for t in unique_tickers if t not in cached]

    if missing:
        logger.info("Fetching fresh US fundamentals for %d tickers (%d cached)...", len(missing), len(cached))
        fetched_items: list[tuple[str, str, dict[str, Any]]] = []
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(_fetch_single_us_fundamental, t): t for t in missing}
            for fut in as_completed(futures):
                t, payload = fut.result()
                if payload:
                    cached[t] = payload
                    fetched_items.append((t, "US", payload))
        if fetched_items:
            db.upsert_fundamentals(fetched_items)
            time.sleep(0.2)

    return cached
