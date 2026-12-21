"""Per-stock company news, outlook, and material announcement (重訊 / SEC) fetcher."""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote_plus

import requests

logger = logging.getLogger("data.stock_news")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}

TW_ANNOUNCE_KWS = ("重訊", "重大訊息", "公告", "董事會", "庫藏股", "併購", "增資", "減資", "處分", "解盲", "股利", "配息")
TW_OUTLOOK_KWS = ("法說", "展望", "訂單", "擴產", "財報", "營收", "EPS", "獲利", "目標價", "外資", "看旺", "成長", "新藥", "AI")

US_ANNOUNCE_KWS = ("8-k", "sec ", "filing", "merger", "acquir", "buyback", "dividend", "fda", "ceo", "lawsuit", "recall", "split", "guidance")
US_OUTLOOK_KWS = ("earnings", "outlook", "forecast", "upgrade", "downgrade", "price target", "revenue", "contract", "deal", "growth", "ai ", "analyst")

LOW_SIGNAL_SOURCES = ("stockinvest", "walletinvestor", "coinpedia", "gov capital", "macroaxis", "defense world")


def _parse_pub_mmdd(pub_str: str) -> str:
    if not pub_str:
        return ""
    try:
        dt = parsedate_to_datetime(pub_str)
        return dt.strftime("%m/%d")
    except Exception:
        return ""


def _split_gnews_title(raw_title: str) -> tuple[str, str]:
    """Google News RSS titles follow `Headline - Source Name`."""
    t = (raw_title or "").strip()
    if " - " in t:
        head, src = t.rsplit(" - ", 1)
        if 1 <= len(src.strip()) <= 36:
            return head.strip(), src.strip()
    return t, "News"


def _classify_headline(title: str, market: str) -> str:
    tl = title.lower()
    if market == "TW":
        if any(k in title for k in TW_ANNOUNCE_KWS):
            return "📢 重訊/公告"
        if any(k.lower() in tl for k in TW_OUTLOOK_KWS):
            return "🔮 展望/財報"
        return "📰 公司動態"
    if any(k in tl for k in US_ANNOUNCE_KWS):
        return "📢 重大公告"
    if any(k in tl for k in US_OUTLOOK_KWS):
        return "🔮 展望/財報"
    return "📰 外媒動態"


def _fetch_gnews_rss(query: str, market: str, limit: int = 6, timeout: int = 12) -> list[dict[str, str]]:
    if market == "TW":
        url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
    else:
        url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=timeout)
        resp.raise_for_status()
        root = ET.fromstring(resp.text)
    except Exception as exc:
        logger.debug("Google News RSS failed for %s: %s", query, exc)
        return []

    results: list[dict[str, str]] = []
    for item in root.findall(".//item")[: limit * 2]:
        raw_title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = _parse_pub_mmdd(item.findtext("pubDate") or "")
        if not raw_title or not link.startswith("http"):
            continue
        headline, source = _split_gnews_title(raw_title)
        if any(bad in source.lower() for bad in LOW_SIGNAL_SOURCES):
            continue
        results.append(
            {
                "title": headline,
                "source": source,
                "date": pub,
                "url": link,
                "category": _classify_headline(headline, market),
            }
        )
        if len(results) >= limit:
            break
    return results


def _clean_us_company_name(name: str) -> str:
    cleaned = re.sub(
        r"\b(Inc\.?|Corp\.?|Corporation|Company|Co\.?|Ltd\.?|PLC|Holdings|Group|Class [A-Z]|\(.*?\))\b",
        "",
        name or "",
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"[,.;]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def fetch_single_stock_news(stock: dict[str, Any], max_items: int = 3) -> list[dict[str, str]]:
    """Fetch recent company-specific catalyst, outlook & material announcement news links."""
    market = str(stock.get("market") or "US").upper()
    code = str(stock.get("code") or "").strip()
    name = str(stock.get("name") or "").strip()

    articles: list[dict[str, str]] = []
    if market == "TW":
        clean_name = name.replace("-KY", "").replace("*", "").strip()
        q1 = f'"{clean_name}" (重訊 OR 重大訊息 OR 法說 OR 展望 OR 財報 OR 營收 OR 訂單 OR 股價) when:21d'
        articles = _fetch_gnews_rss(q1, "TW", limit=max_items + 2)
        if len(articles) < 2:
            q2 = f'"{clean_name}" OR {code} when:45d'
            articles.extend(_fetch_gnews_rss(q2, "TW", limit=max_items + 2))
        # Filter to ensure headline actually relates to this company (and avoid substring collisions like 聯華 vs 聯華食)
        def _matches_tw(title: str) -> bool:
            if code and code in title:
                return True
            if not clean_name or clean_name not in title:
                return False
            if len(clean_name) == 2 and f"{clean_name}食" in title and code not in title:
                return False
            return True

        filtered = [a for a in articles if _matches_tw(a["title"])]
        articles = filtered or articles
    else:
        short_name = _clean_us_company_name(name)
        name_part = f'"{short_name}"' if short_name and len(short_name) >= 3 else code
        q1 = f'({code} OR {name_part}) (earnings OR guidance OR outlook OR SEC OR forecast OR contract OR upgrade OR stock) when:14d'
        articles = _fetch_gnews_rss(q1, "US", limit=max_items + 2)
        if len(articles) < 2:
            q2 = f'{code} {short_name} stock when:30d'
            articles.extend(_fetch_gnews_rss(q2, "US", limit=max_items + 2))
        tok_code = code.lower()
        tok_first = short_name.split()[0].lower() if short_name else ""
        filtered = [
            a for a in articles
            if (tok_code and re.search(rf"\b{re.escape(tok_code)}\b", a["title"].lower()))
            or (tok_first and len(tok_first) >= 3 and tok_first in a["title"].lower())
        ]
        articles = filtered or articles

    # Deduplicate and prefer announcement/outlook headlines first
    seen_titles: set[str] = set()
    unique: list[dict[str, str]] = []
    for a in articles:
        key = a["title"][:28].lower()
        if key in seen_titles:
            continue
        seen_titles.add(key)
        unique.append(a)

    priority = {"📢 重訊/公告": 0, "📢 重大公告": 0, "🔮 展望/財報": 1}
    unique.sort(key=lambda x: priority.get(x["category"], 2))
    chosen = unique[:max_items]

    refs: list[dict[str, str]] = []
    for a in chosen:
        date_prefix = f"{a['date']} " if a.get("date") else ""
        label = f"{date_prefix}{a['source']}｜{a['title']}"
        if len(label) > 84:
            label = label[:83] + "…"
        refs.append(
            {
                "category": a["category"],
                "label": label,
                "url": a["url"],
                "source": a["source"],
            }
        )

    # Always append 1 official announcement / disclosure lookup link (NOT generic Yahoo metrics!)
    if market == "TW":
        clean_name = name.replace("-KY", "").replace("*", "").strip()
        refs.append(
            {
                "category": "🏛️ 官方重訊",
                "label": f"公開資訊觀測站 (MOPS)／{code} {clean_name} 重大訊息查詢",
                "url": f"https://news.google.com/search?q={quote_plus(f'{code} {clean_name} 重訊 OR 重大訊息 OR 法說')}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
                "source": "重訊專查",
            }
        )
    else:
        refs.append(
            {
                "category": "🏛️ SEC重訊",
                "label": f"SEC EDGAR 官方申報 ({code} 8-K 重大訊息 / 10-Q 財報)",
                "url": f"https://www.sec.gov/edgar/search/#/q={quote_plus(code)}&forms=8-K,10-Q,10-K",
                "source": "SEC EDGAR",
            }
        )
    return refs


def fetch_stock_news_batch(
    stocks: list[dict[str, Any]], max_workers: int = 10, max_items: int = 3
) -> dict[str, list[dict[str, str]]]:
    """Concurrently fetch company-specific news & announcement links for selected stocks."""
    unique_stocks: dict[str, dict[str, Any]] = {}
    for s in stocks:
        t = str(s.get("ticker") or "").strip()
        if t and t not in unique_stocks:
            unique_stocks[t] = s

    results: dict[str, list[dict[str, str]]] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {pool.submit(fetch_single_stock_news, s, max_items): t for t, s in unique_stocks.items()}
        for fut in as_completed(futs):
            t = futs[fut]
            try:
                results[t] = fut.result()
            except Exception as exc:
                logger.debug("Company news fetch failed for %s: %s", t, exc)
                results[t] = []

    hit_cnt = sum(1 for v in results.values() if len(v) > 1)
    logger.info("Fetched company-specific news/announcements for %d/%d selected stocks", hit_cnt, len(unique_stocks))
    return results


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    sample = [
        {"ticker": "2330.TW", "code": "2330", "market": "TW", "name": "台積電"},
        {"ticker": "1229.TW", "code": "1229", "market": "TW", "name": "聯華"},
        {"ticker": "6446.TW", "code": "6446", "market": "TW", "name": "藥華藥"},
        {"ticker": "GOOGL", "code": "GOOGL", "market": "US", "name": "Alphabet Inc. (Class A)"},
        {"ticker": "HWM", "code": "HWM", "market": "US", "name": "Howmet Aerospace"},
    ]
    out = fetch_stock_news_batch(sample)
    for k, items in out.items():
        print(f"=== {k} ===")
        for it in items:
            print(f"  [{it['category']}] {it['label']} -> {it['url'][:60]}")
