"""Free first-hand foreign & Taiwan financial/geopolitical/tech RSS news aggregator."""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from html import unescape
import re
from typing import Any

import requests

logger = logging.getLogger("cloud.news_rss")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}

# Authoritative first-hand foreign & Taiwan RSS feeds grouped by the user's 3 briefing pillars
RSS_PILLARS: list[dict[str, Any]] = [
    {
        "marker": "【國際地緣與美股】",
        "title": "國際地緣政治、央行與美股焦點（國外一手來源）",
        "feeds": [
            ("CNBC Markets", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=15839135"),
            ("CNBC World", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100727362"),
            ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories"),
            ("BBC Business", "https://feeds.bbci.co.uk/news/business/rss.xml"),
            ("BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml"),
            (
                "Reuters/Global Markets",
                "https://news.google.com/rss/search?q=Federal+Reserve+OR+Wall+Street+OR+oil+geopolitics+when:2d&hl=en-US&gl=US&ceid=US:en",
            ),
        ],
        "max_items_per_feed": 5,
    },
    {
        "marker": "【台灣政經與台股】",
        "title": "台灣政經、台股盤勢與台海動態",
        "feeds": [
            (
                "台灣財經台股",
                "https://news.google.com/rss/search?q=%E5%8F%B0%E8%82%A1+OR+%E5%A4%96%E8%B3%87+OR+%E5%8F%B0%E7%81%A3%E5%A4%AE%E8%A1%8C+when:2d&hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
            ),
            (
                "外媒台灣與台海",
                "https://news.google.com/rss/search?q=Taiwan+TSMC+OR+Taiwan+Strait+defense+when:2d&hl=en-US&gl=US&ceid=US:en",
            ),
        ],
        "max_items_per_feed": 8,
    },
    {
        "marker": "【前瞻科技與資安】",
        "title": "前瞻科技、AI、半導體與資安動態（國外一手來源）",
        "feeds": [
            ("TechCrunch", "https://techcrunch.com/feed/"),
            ("The Hacker News", "https://feeds.feedburner.com/TheHackersNews"),
            ("BleepingComputer", "https://www.bleepingcomputer.com/feed/"),
            ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/technology-lab"),
            (
                "Global AI & Chips",
                "https://news.google.com/rss/search?q=AI+semiconductor+OR+NVIDIA+OR+HBM+memory+OR+cybersecurity+CVE+when:2d&hl=en-US&gl=US&ceid=US:en",
            ),
        ],
        "max_items_per_feed": 5,
    },
]

_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _clean_text(s: str | None, max_len: int = 220) -> str:
    if not s:
        return ""
    plain = _HTML_TAG_RE.sub(" ", unescape(s))
    plain = re.sub(r"\s+", " ", plain).strip()
    return plain[:max_len]


def _parse_rss_xml(xml_text: str, source_name: str, limit: int = 5) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return items

    # Support both RSS <item> and Atom <entry>
    nodes = root.findall(".//item")
    if not nodes:
        nodes = root.findall(".//{http://www.w3.org/2005/Atom}entry")

    for node in nodes[:limit]:
        title = ""
        desc = ""
        pub = ""
        link = ""
        for child in node:
            tag = child.tag.split("}")[-1].lower()
            if tag == "title" and not title:
                title = _clean_text(child.text, 180)
            elif tag in ("description", "summary") and not desc:
                desc = _clean_text(child.text, 220)
            elif tag in ("pubdate", "published", "updated") and not pub:
                pub = (child.text or "").strip()[:32]
            elif tag == "link" and not link:
                href = (child.attrib.get("href") or "").strip()
                txt = (child.text or "").strip()
                candidate = href or txt
                if candidate.startswith("http"):
                    link = candidate
        if title:
            items.append({"source": source_name, "title": title, "summary": desc, "date": pub, "url": link})
    return items


def _fetch_single_feed(source_name: str, url: str, limit: int) -> list[dict[str, str]]:
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        return _parse_rss_xml(resp.text, source_name, limit=limit)
    except Exception as exc:
        logger.debug("RSS fetch failed for %s: %s", source_name, exc)
        return []


def fetch_rss_briefings(run_date: str) -> list[dict[str, str]]:
    """Fetch fresh first-hand foreign & Taiwan news across all 3 pillars as structured briefings."""
    briefings: list[dict[str, str]] = []

    for pillar in RSS_PILLARS:
        collected: list[dict[str, str]] = []
        limit = pillar["max_items_per_feed"]
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [
                pool.submit(_fetch_single_feed, src, url, limit)
                for src, url in pillar["feeds"]
            ]
            for fut in as_completed(futures):
                collected.extend(fut.result())

        if not collected:
            continue

        # Deduplicate by title prefix
        seen: set[str] = set()
        lines: list[str] = []
        sources_used: list[str] = []
        deduped_items: list[dict[str, str]] = []
        for it in collected:
            key = it["title"][:45].lower()
            if key in seen:
                continue
            seen.add(key)
            if it["source"] not in sources_used:
                sources_used.append(it["source"])
            snippet = f" — {it['summary']}" if it["summary"] and it["summary"] != it["title"] else ""
            lines.append(f"- [{it['source']}] {it['title']}{snippet}")
            if it.get("url"):
                deduped_items.append(
                    {
                        "source": it["source"],
                        "title": it["title"],
                        "url": it["url"],
                        "pillar": pillar["marker"],
                    }
                )

        briefings.append(
            {
                "marker": pillar["marker"],
                "subject": f"{pillar['marker']}{pillar['title']}（{', '.join(sources_used[:4])}）",
                "date": run_date,
                "body": "\n".join(lines)[:10000],
                "items": deduped_items,
            }
        )

    logger.info("RSS aggregator built %d/3 live briefings (%d total headlines)", len(briefings), sum(b["body"].count("\n- ") + 1 for b in briefings))
    return briefings
