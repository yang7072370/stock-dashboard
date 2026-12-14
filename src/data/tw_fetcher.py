"""Taiwan stock market (TWSE & TPEX) free public data fetcher."""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta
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

VALID_TW_EQUITY_RE = re.compile(r"^[1-9]\d{3}$")


def _to_float(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).strip().replace(",", "").replace("%", "")
    if not s or s in ("-", "--", "---", "N/A", "nan", "None", "除權息", "X"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _get_json(url: str, params: dict[str, Any] | None = None, timeout: int = 25) -> Any:
    try:
        resp = requests.get(url, params=params, headers=HEADERS, timeout=timeout)
        resp.raise_for_status()
        return resp.json()
    except Exception as exc:
        logger.warning("HTTP JSON fetch failed for %s: %s", url, exc)
        return None


def fetch_tw_universe_and_fundamentals(
    db: MarketCacheDB,
    twse_top_n: int = 350,
    tpex_top_n: int = 150,
    min_price: float = 10.0,
    min_daily_turnover: float = 30_000_000,
    extra_codes: set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Fetch TWSE + TPEX high-liquidity stock universe and batch fundamentals."""
    extra_codes = {c.split(".")[0].strip() for c in (extra_codes or set()) if c}
    tw_exchange_map: dict[str, str] = {}
    fundamentals_map: dict[str, dict[str, Any]] = {}

    # 1. TWSE daily quotes (all listed stocks in 1 call)
    twse_quotes = _get_json("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL") or []
    twse_candidates: list[dict[str, Any]] = []
    for row in twse_quotes:
        code = str(row.get("Code", "")).strip()
        if not VALID_TW_EQUITY_RE.match(code) and code not in extra_codes:
            continue
        tw_exchange_map[code] = "TWSE"
        close = _to_float(row.get("ClosingPrice"))
        turnover = _to_float(row.get("TradeValue")) or 0.0
        if code not in extra_codes:
            if close is None or close < min_price or turnover < min_daily_turnover:
                continue
        twse_candidates.append(
            {
                "ticker": f"{code}.TW",
                "market": "TW",
                "code": code,
                "name": str(row.get("Name", code)).strip(),
                "exchange": "TWSE",
                "turnover": turnover,
                "sector": "",
                "sub_industry": "",
            }
        )
    twse_candidates.sort(key=lambda x: x["turnover"], reverse=True)
    # Always keep extra_codes (watchlist / briefing mentions)
    selected_twse = twse_candidates[:twse_top_n]
    selected_twse_codes = {r["code"] for r in selected_twse}
    for r in twse_candidates[twse_top_n:]:
        if r["code"] in extra_codes and r["code"] not in selected_twse_codes:
            selected_twse.append(r)
            selected_twse_codes.add(r["code"])

    # 2. TPEX daily quotes (all OTC stocks in 1 call)
    tpex_quotes = _get_json("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes") or []
    tpex_candidates: list[dict[str, Any]] = []
    for row in tpex_quotes:
        code = str(row.get("SecuritiesCompanyCode", "")).strip()
        if not VALID_TW_EQUITY_RE.match(code) and code not in extra_codes:
            continue
        tw_exchange_map[code] = "TPEX"
        close = _to_float(row.get("Close"))
        turnover = _to_float(row.get("TransactionAmount")) or 0.0
        if code not in extra_codes:
            if close is None or close < min_price or turnover < min_daily_turnover:
                continue
        tpex_candidates.append(
            {
                "ticker": f"{code}.TWO",
                "market": "TW",
                "code": code,
                "name": str(row.get("CompanyName", code)).strip(),
                "exchange": "TPEX",
                "turnover": turnover,
                "sector": "",
                "sub_industry": "",
            }
        )
    tpex_candidates.sort(key=lambda x: x["turnover"], reverse=True)
    selected_tpex = tpex_candidates[:tpex_top_n]
    selected_tpex_codes = {r["code"] for r in selected_tpex}
    for r in tpex_candidates[tpex_top_n:]:
        if r["code"] in extra_codes and r["code"] not in selected_tpex_codes:
            selected_tpex.append(r)
            selected_tpex_codes.add(r["code"])

    universe = selected_twse + selected_tpex
    if not universe:
        logger.warning("Live TWSE/TPEX fetch returned empty; falling back to cached TW universe.")
        cached = db.get_universe("TW")
        for r in cached:
            tw_exchange_map[r["code"]] = r.get("exchange", "TWSE")
        return cached, tw_exchange_map

    ticker_by_code = {r["code"]: r["ticker"] for r in universe}
    item_by_code = {r["code"]: r for r in universe}

    def _fund(code: str) -> dict[str, Any]:
        t = ticker_by_code[code]
        if t not in fundamentals_map:
            fundamentals_map[t] = {"code": code, "market": "TW"}
        return fundamentals_map[t]

    # 3. Valuation: PE / PB / Dividend Yield (TWSE + TPEX)
    twse_val = _get_json("https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL") or []
    for row in twse_val:
        code = str(row.get("Code", "")).strip()
        if code in ticker_by_code:
            f = _fund(code)
            f["pe"] = _to_float(row.get("PEratio"))
            f["pb"] = _to_float(row.get("PBratio"))
            f["dividend_yield"] = _to_float(row.get("DividendYield"))

    tpex_val = _get_json("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis") or []
    for row in tpex_val:
        code = str(row.get("SecuritiesCompanyCode", "")).strip()
        if code in ticker_by_code:
            f = _fund(code)
            f["pe"] = _to_float(row.get("PriceEarningRatio"))
            f["pb"] = _to_float(row.get("PriceBookRatio"))
            f["dividend_yield"] = _to_float(row.get("YieldRatio"))

    # 4. Monthly Revenue + Industry Sector (TWSE + TPEX)
    for url in (
        "https://openapi.twse.com.tw/v1/opendata/t187ap05_L",
        "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O",
    ):
        rev_rows = _get_json(url) or []
        for row in rev_rows:
            code = str(row.get("公司代號", "")).strip()
            if code in ticker_by_code:
                sector = str(row.get("產業別", "")).strip()
                if sector:
                    item_by_code[code]["sector"] = sector
                f = _fund(code)
                f["sector"] = sector
                f["rev_mom"] = _to_float(row.get("營業收入-上月比較增減(%)"))
                f["rev_yoy"] = _to_float(row.get("營業收入-去年同月增減(%)"))
                f["cum_rev_yoy"] = _to_float(row.get("累計營業收入-前期比較增減(%)"))
                f["rev_month"] = str(row.get("資料年月", "")).strip()

    # 5. Quarterly EPS & Operating Margin (TWSE + TPEX)
    for url in (
        "https://openapi.twse.com.tw/v1/opendata/t187ap14_L",
        "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap14_O",
    ):
        eps_rows = _get_json(url) or []
        for row in eps_rows:
            code = str(row.get("公司代號", "")).strip()
            if code in ticker_by_code:
                f = _fund(code)
                f["eps_quarterly"] = _to_float(row.get("基本每股盈餘(元)"))
                rev = _to_float(row.get("營業收入"))
                op_inc = _to_float(row.get("營業利益"))
                net_inc = _to_float(row.get("稅後淨利"))
                if rev and rev > 0:
                    if op_inc is not None:
                        f["operating_margin"] = round((op_inc / rev) * 100.0, 2)
                    if net_inc is not None:
                        f["net_margin"] = round((net_inc / rev) * 100.0, 2)
                f["eps_period"] = f"{row.get('年度', '')}Q{row.get('季別', '')}".strip("Q")

    db.upsert_universe(universe)
    db.upsert_fundamentals((t, "TW", payload) for t, payload in fundamentals_map.items())
    logger.info(
        "TW universe ready: %d listed + %d OTC = %d stocks",
        len(selected_twse),
        len(selected_tpex),
        len(universe),
    )
    return universe, tw_exchange_map


def fetch_twse_chips_history(db: MarketCacheDB, lookback_trading_days: int = 8) -> int:
    """Fetch recent TWSE T86 institutional & MI_MARGN margin data into SQLite cache."""
    cached_dates = db.get_cached_tw_chip_dates(limit=20)
    fetched_days = 0
    cursor = datetime.now()
    checked = 0

    while fetched_days < lookback_trading_days and checked < 20:
        checked += 1
        if cursor.weekday() >= 5:
            cursor -= timedelta(days=1)
            continue
        d_iso = cursor.strftime("%Y-%m-%d")
        d_twse = cursor.strftime("%Y%m%d")
        cursor -= timedelta(days=1)

        if d_iso in cached_dates:
            fetched_days += 1
            continue

        # 1. T86 Institutional Investors
        t86 = _get_json(
            "https://www.twse.com.tw/rwd/zh/fund/T86",
            params={"response": "json", "date": d_twse, "selectType": "ALLBUT0999"},
            timeout=20,
        )
        if not t86 or t86.get("stat") != "OK" or not t86.get("data"):
            time.sleep(0.5)
            continue

        fields = [str(x).strip() for x in t86.get("fields", [])]
        idx_code = 0
        idx_foreign = next((i for i, f in enumerate(fields) if "外陸資買賣超股數" in f), None)
        idx_trust = next((i for i, f in enumerate(fields) if "投信買賣超股數" in f), None)
        idx_dealer = next((i for i, f in enumerate(fields) if f == "自營商買賣超股數"), None)
        idx_total = next((i for i, f in enumerate(fields) if "三大法人買賣超股數" in f), None)

        chip_rows = []
        for row in t86["data"]:
            if len(row) <= max(filter(None, [idx_code, idx_foreign, idx_trust, idx_total]), default=0):
                continue
            code = str(row[idx_code]).strip()
            if not VALID_TW_EQUITY_RE.match(code):
                continue
            foreign_net = (_to_float(row[idx_foreign]) or 0.0) if idx_foreign is not None else 0.0
            trust_net = (_to_float(row[idx_trust]) or 0.0) if idx_trust is not None else 0.0
            dealer_net = (_to_float(row[idx_dealer]) or 0.0) if idx_dealer is not None else 0.0
            total_net = (
                (_to_float(row[idx_total]) or 0.0)
                if idx_total is not None
                else (foreign_net + trust_net + dealer_net)
            )
            chip_rows.append(
                {
                    "code": code,
                    "trade_date": d_iso,
                    "foreign_net": foreign_net,
                    "trust_net": trust_net,
                    "dealer_net": dealer_net,
                    "total_inst_net": total_net,
                }
            )
        if chip_rows:
            db.upsert_tw_chips(chip_rows)
            fetched_days += 1

        # 2. MI_MARGN Margin & Short balances (best effort for newest 3 trading days)
        if fetched_days <= 3:
            time.sleep(0.6)
            margn = _get_json(
                "https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN",
                params={"response": "json", "date": d_twse, "selectType": "ALL"},
                timeout=20,
            )
            if margn and margn.get("stat") == "OK":
                tables = margn.get("tables", [])
                stock_tbl = next(
                    (t for t in tables if "融資融券彙總" in str(t.get("title", "")) or len(t.get("data", [])) > 100),
                    None,
                )
                if stock_tbl and stock_tbl.get("data"):
                    margin_rows = []
                    for r in stock_tbl["data"]:
                        if len(r) < 13:
                            continue
                        code = str(r[0]).strip()
                        if not VALID_TW_EQUITY_RE.match(code):
                            continue
                        m_prev = _to_float(r[5])
                        m_curr = _to_float(r[6])
                        s_prev = _to_float(r[11])
                        s_curr = _to_float(r[12])
                        margin_rows.append(
                            {
                                "code": code,
                                "trade_date": d_iso,
                                "margin_balance": m_curr,
                                "margin_change": (m_curr - m_prev) if (m_curr is not None and m_prev is not None) else None,
                                "short_balance": s_curr,
                                "short_change": (s_curr - s_prev) if (s_curr is not None and s_prev is not None) else None,
                            }
                        )
                    if margin_rows:
                        db.upsert_tw_margin(margin_rows)

        time.sleep(0.7)

    logger.info("TWSE institutional chips ready for %d recent trading days", fetched_days)
    return fetched_days


def enrich_tw_chips_with_finmind(
    db: MarketCacheDB, codes: list[str], lookback_days: int = 20
) -> int:
    """Use FinMind free API selectively for OTC stocks or top candidates missing T86 history."""
    if not codes:
        return 0
    start_date = (datetime.now() - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    enriched = 0
    for code in codes:
        clean_code = str(code).split(".")[0].strip()
        existing = db.load_tw_chips(clean_code, limit_days=6)
        if len(existing) >= 5:
            continue
        payload = _get_json(
            "https://api.finmindtrade.com/api/v4/data",
            params={
                "dataset": "TaiwanStockInstitutionalInvestorsBuySell",
                "data_id": clean_code,
                "start_date": start_date,
            },
            timeout=15,
        )
        if not payload or payload.get("status") != 200 or not payload.get("data"):
            time.sleep(0.25)
            continue

        by_date: dict[str, dict[str, float]] = {}
        for row in payload["data"]:
            d = str(row.get("date", ""))[:10]
            name = str(row.get("name", ""))
            net = (_to_float(row.get("buy")) or 0.0) - (_to_float(row.get("sell")) or 0.0)
            entry = by_date.setdefault(d, {"foreign_net": 0.0, "trust_net": 0.0, "dealer_net": 0.0})
            if "Foreign" in name:
                entry["foreign_net"] += net
            elif "Investment_Trust" in name:
                entry["trust_net"] += net
            elif "Dealer" in name:
                entry["dealer_net"] += net

        rows = [
            {
                "code": clean_code,
                "trade_date": d,
                "foreign_net": vals["foreign_net"],
                "trust_net": vals["trust_net"],
                "dealer_net": vals["dealer_net"],
                "total_inst_net": vals["foreign_net"] + vals["trust_net"] + vals["dealer_net"],
            }
            for d, vals in by_date.items()
        ]
        if rows:
            db.upsert_tw_chips(rows)
            enriched += 1
        time.sleep(0.25)
    logger.info("FinMind enriched chips for %d TW stocks", enriched)
    return enriched


def batch_download_prices(
    db: MarketCacheDB,
    tickers: list[str],
    chunk_size: int = 60,
    price_ttl_hours: int = 12,
) -> int:
    """Batch-download OHLCV via yfinance with incremental SQLite caching."""
    unique_tickers = list(dict.fromkeys(tickers))
    if not unique_tickers:
        return 0

    latest_dates = db.get_latest_price_dates(unique_tickers)
    today_str = datetime.now().strftime("%Y-%m-%d")
    yesterday_str = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    stale_cutoff = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%d")

    full_fetch: list[str] = []
    inc_fetch: list[str] = []

    for t in unique_tickers:
        last_d = latest_dates.get(t)
        if not last_d:
            full_fetch.append(t)
        elif last_d < stale_cutoff:
            inc_fetch.append(t)
        elif last_d < yesterday_str and price_ttl_hours <= 24:
            inc_fetch.append(t)
        elif last_d < today_str and datetime.now().weekday() < 5:
            inc_fetch.append(t)

    updated = 0
    for fetch_list, period in ((full_fetch, "1y"), (inc_fetch, "1mo")):
        for i in range(0, len(fetch_list), chunk_size):
            chunk = fetch_list[i : i + chunk_size]
            try:
                data = yf.download(
                    tickers=chunk,
                    period=period,
                    interval="1d",
                    auto_adjust=True,
                    group_by="ticker",
                    threads=True,
                    progress=False,
                )
            except Exception as exc:
                logger.warning("yfinance batch download error (%s): %s", period, exc)
                continue

            if data is None or data.empty:
                continue

            if len(chunk) == 1:
                t = chunk[0]
                if isinstance(data.columns, pd.MultiIndex):
                    if t in data.columns.get_level_values(0):
                        sub = data[t].dropna(how="all")
                    else:
                        sub = data.droplevel(0, axis=1).dropna(how="all")
                else:
                    sub = data.dropna(how="all")
                if not sub.empty:
                    db.upsert_prices_df(t, sub)
                    updated += 1
            else:
                if isinstance(data.columns, pd.MultiIndex):
                    top_level = set(data.columns.get_level_values(0))
                    for t in chunk:
                        if t in top_level:
                            sub = data[t].dropna(how="all")
                            if not sub.empty and "Close" in sub.columns:
                                db.upsert_prices_df(t, sub)
                                updated += 1
            time.sleep(0.3)

    logger.info(
        "Batch OHLCV complete: %d updated (%d full, %d incremental, %d total tickers)",
        updated,
        len(full_fetch),
        len(inc_fetch),
        len(unique_tickers),
    )
    return updated
