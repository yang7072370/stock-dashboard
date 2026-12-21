"""Daily public market observation fetcher for Li Zhenyu & You Tinghao (free RSS/Podcast)."""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from typing import Any
from urllib.parse import quote_plus

import requests

logger = logging.getLogger("cloud.expert_feeds")

TAIPEI_TZ = timezone(timedelta(hours=8))

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}

_HTML_TAG_RE = re.compile(r"<[^>]+>")

# Financial/macro relevance keywords to avoid namesake collisions or pure lifestyle profiles
_FINANCE_KEYWORDS = (
    "台新",
    "經濟",
    "總經",
    "股市",
    "台股",
    "美股",
    "聯準會",
    "央行",
    "升息",
    "降息",
    "利率",
    "美元",
    "美債",
    "殖利率",
    "通膨",
    "景氣",
    "燈號",
    "pmi",
    "ai",
    "輝達",
    "台積電",
    "半導體",
    "晶片",
    "供應鏈",
    "eps",
    "關稅",
    "房市",
    "房貸",
    "外資",
    "內資",
    "財訊",
    "進場",
    "投資",
    "反彈",
    "空頭",
    "多頭",
    "封關",
    "行情",
    "甲骨文",
    "信用管制",
    "貸款",
    "財經",
)

_LIFESTYLE_NOISE = (
    "系上",
    "最後一名",
    "職涯",
    "求學",
    "家庭生活",
    "婚禮",
    "星座",
)

_SC_BOILERPLATE_MARKERS = (
    "開盤前30分鐘",
    "參加財經皓角",
    "我的粉絲專頁",
    "網站參加會員",
    "如有疑問",
    "打賞網址",
    "免責聲明",
)

EXPERT_CONFIGS: dict[str, dict[str, Any]] = {
    "li_zhenyu": {
        "name": "李鎮宇",
        "name_aliases": ("李鎮宇",),
        "role": "總經與利率估值",
        "icon": "🌐",
        "feeds": [
            (
                "媒體專訪/專欄",
                "https://news.google.com/rss/search?q="
                + quote_plus("李鎮宇 (台新 OR 經濟學家 OR 股市 OR 台股 OR 美股 OR 聯準會 OR 央行 OR AI OR 美元 OR 美債 OR 關稅 OR 房市) when:4d")
                + "&hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
            ),
        ],
    },
    "you_tinghao": {
        "name": "游庭皓",
        "name_aliases": ("游庭皓", "財經皓角", "早晨財經速解讀"),
        "role": "景氣循環與盤勢",
        "icon": "🧭",
        "feeds": [
            (
                "財經皓角 Podcast",
                "https://feeds.soundcloud.com/users/soundcloud:users:735679489/sounds.rss",
            ),
            (
                "財經報導/粉專引述",
                "https://news.google.com/rss/search?q="
                + quote_plus("游庭皓 OR 財經皓角 when:3d")
                + "&hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
            ),
        ],
    },
}


def _clean_text(s: str | None, max_len: int = 240) -> str:
    if not s:
        return ""
    plain = _HTML_TAG_RE.sub(" ", unescape(s))
    plain = re.sub(r"\s+", " ", plain).strip()
    return plain[:max_len]


def _clean_soundcloud_desc(desc: str) -> str:
    """Strip recurring SoundCloud promo boilerplate so only market commentary remains."""
    if not desc:
        return ""
    out = desc
    for marker in _SC_BOILERPLATE_MARKERS:
        idx = out.find(marker)
        if idx != -1:
            out = out[:idx].strip()
    return out[:180]


def _parse_pub_datetime(pub_raw: str) -> datetime | None:
    if not pub_raw:
        return None
    txt = pub_raw.strip()
    try:
        dt = parsedate_to_datetime(txt)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(TAIPEI_TZ)
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(TAIPEI_TZ)
    except Exception:
        return None


def compute_freshness_window(run_date: str) -> tuple[datetime, datetime, str]:
    """Return (cutoff_start, cutoff_end, label) in Taipei time for daily updates.

    On Tuesday-Sunday: captures anything published since previous day 08:00 Taipei
    (covering post-08:30 updates from yesterday through today's morning run).
    On Monday: extends back to Friday 08:00 Taipei so weekend interviews/posts are included.
    """
    try:
        base = datetime.strptime(run_date, "%Y-%m-%d").replace(tzinfo=TAIPEI_TZ)
    except ValueError:
        now = datetime.now(TAIPEI_TZ)
        base = now.replace(hour=0, minute=0, second=0, microsecond=0)

    lookback_days = 3 if base.weekday() == 0 else 1
    start_dt = (base - timedelta(days=lookback_days)).replace(hour=8, minute=0, second=0, microsecond=0)
    end_dt = base + timedelta(days=1, hours=0)
    label = f"自 {start_dt.strftime('%m/%d %H:%M')} 起"
    return start_dt, end_dt, label


def _is_market_relevant(title: str, summary: str, expert_cfg: dict[str, Any], is_podcast: bool) -> bool:
    raw_text = f"{title} {summary}"
    combined = raw_text.lower()
    if is_podcast:
        return bool(title.strip())
    aliases = expert_cfg.get("name_aliases") or (expert_cfg["name"],)
    if not any(alias in raw_text for alias in aliases):
        return False
    has_finance = any(kw in combined for kw in _FINANCE_KEYWORDS)
    if not has_finance:
        return False
    # Filter pure personal career/biography interviews unless tied to concrete market analysis
    if any(noise in combined for noise in _LIFESTYLE_NOISE):
        strong_mkt = ("台股", "美股", "聯準會", "央行", "輝達", "台積電", "降息", "升息", "景氣燈號")
        if not any(m in combined for m in strong_mkt):
            return False
    return True


def parse_expert_rss_xml(
    xml_text: str,
    default_source: str,
    expert_cfg: dict[str, Any],
    start_dt: datetime,
    end_dt: datetime,
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Parse RSS/Atom XML and retain only fresh, market-relevant items within [start_dt, end_dt]."""
    items: list[dict[str, Any]] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return items

    is_podcast = "podcast" in default_source.lower()
    nodes = root.findall(".//item")
    if not nodes:
        nodes = root.findall(".//{http://www.w3.org/2005/Atom}entry")

    for node in nodes[:20]:
        title = ""
        desc = ""
        pub_raw = ""
        link = ""
        src_el = ""
        for child in node:
            tag = child.tag.split("}")[-1].lower()
            if tag == "title" and not title:
                title = _clean_text(child.text, 220)
            elif tag in ("description", "summary") and not desc:
                desc = _clean_text(child.text, 260)
            elif tag in ("pubdate", "published", "updated") and not pub_raw:
                pub_raw = (child.text or "").strip()
            elif tag == "link" and not link:
                href = (child.attrib.get("href") or "").strip()
                txt = (child.text or "").strip()
                cand = href or txt
                if cand.startswith("http"):
                    link = cand
            elif tag == "source" and not src_el:
                src_el = _clean_text(child.text, 40)

        if not title or not link:
            continue

        # Strip Google News trailing " - Publisher" into cleaner title + source label
        source_label = src_el or default_source
        if " - " in title and not is_podcast:
            parts = title.rsplit(" - ", 1)
            if len(parts[1]) <= 24:
                title = parts[0].strip()
                if not src_el:
                    source_label = parts[1].strip()

        # Trim recurring channel prefixes / promo boilerplate in titles & descriptions
        title = re.sub(r"^游庭皓的財經皓角[\s.。·•\-:：]+", "", title).strip()
        for marker in _SC_BOILERPLATE_MARKERS:
            idx = title.find(marker)
            if idx > 15:
                title = title[:idx].strip()
        desc = _clean_soundcloud_desc(desc)
        desc = re.sub(r"^游庭皓的財經皓角[\s.。·•\-:：]+", "", desc).strip()

        pub_dt = _parse_pub_datetime(pub_raw)
        if pub_dt is None or not (start_dt <= pub_dt <= end_dt):
            continue

        if not _is_market_relevant(title, desc, expert_cfg, is_podcast=is_podcast):
            continue

        items.append(
            {
                "title": title[:140],
                "source": source_label,
                "url": link,
                "published_at": pub_dt.strftime("%m/%d %H:%M"),
                "pub_ts": pub_dt.timestamp(),
                "summary": desc if desc and desc != title else "",
            }
        )
        if len(items) >= limit:
            break

    return items


def _fetch_one_expert_feed(
    source_name: str,
    url: str,
    expert_cfg: dict[str, Any],
    start_dt: datetime,
    end_dt: datetime,
) -> list[dict[str, Any]]:
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        return parse_expert_rss_xml(resp.text, source_name, expert_cfg, start_dt, end_dt)
    except Exception as exc:
        logger.debug("Expert feed failed (%s - %s): %s", expert_cfg["name"], source_name, exc)
        return []


def fetch_daily_expert_observations(run_date: str) -> dict[str, Any]:
    """Fetch today's fresh public market observations for Li Zhenyu & You Tinghao."""
    start_dt, end_dt, window_label = compute_freshness_window(run_date)
    experts_out: dict[str, dict[str, Any]] = {}

    for key, cfg in EXPERT_CONFIGS.items():
        raw_items: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=len(cfg["feeds"])) as pool:
            futs = [
                pool.submit(_fetch_one_expert_feed, src, url, cfg, start_dt, end_dt)
                for src, url in cfg["feeds"]
            ]
            for fut in as_completed(futs):
                raw_items.extend(fut.result())

        # Sort newest first (prefer direct Podcast link over duplicate reposts), then deduplicate
        raw_items.sort(
            key=lambda x: (1 if "podcast" in x.get("source", "").lower() else 0, x.get("pub_ts", 0.0)),
            reverse=True,
        )
        deduped: list[dict[str, str]] = []
        seen_keys: set[str] = set()
        for it in raw_items:
            t_key = re.sub(r"[\s.。·•\-:：?!？！【】()（）/]+", "", it["title"])[:22].lower()
            if t_key in seen_keys or it["url"] in seen_keys:
                continue
            seen_keys.add(t_key)
            seen_keys.add(it["url"])
            deduped.append(
                {
                    "title": it["title"],
                    "source": it["source"],
                    "url": it["url"],
                    "published_at": it["published_at"],
                    "summary": it.get("summary", ""),
                }
            )
            if len(deduped) >= 4:
                break

        has_upd = len(deduped) > 0
        # Deterministic fallback summary if Gemini doesn't enrich it
        fallback_summary = ""
        if has_upd:
            fallback_summary = "；".join(x["title"] for x in deduped[:2])

        experts_out[key] = {
            "name": cfg["name"],
            "role": cfg["role"],
            "icon": cfg["icon"],
            "has_update": has_upd,
            "summary": fallback_summary,
            "items": deduped,
        }
        logger.info(
            "Expert observation [%s]: %s (%d fresh item(s), window %s)",
            cfg["name"],
            "UPDATED" if has_upd else "NO UPDATE",
            len(deduped),
            window_label,
        )

    return {
        "run_date": run_date,
        "window_label": window_label,
        "experts": experts_out,
    }


def build_expert_briefing_for_gemini(expert_obs: dict[str, Any]) -> dict[str, str] | None:
    """Convert fresh daily expert observations into a briefing block for Gemini macro extraction."""
    experts = (expert_obs or {}).get("experts") or {}
    lines: list[str] = []
    active_names: list[str] = []
    for key in ("li_zhenyu", "you_tinghao"):
        info = experts.get(key) or {}
        if not info.get("has_update"):
            continue
        active_names.append(info.get("name", key))
        lines.append(f"【{info.get('name')}（{info.get('role')}）今日最新公開觀點】")
        for it in info.get("items") or []:
            snip = f" — {it['summary']}" if it.get("summary") else ""
            lines.append(f"- [{it['source']}｜{it['published_at']}] {it['title']}{snip}")

    if not lines:
        return None
    return {
        "marker": "【專家公開市場觀察】",
        "subject": f"【專家公開市場觀察】{'、'.join(active_names)}最新市場觀點",
        "date": expert_obs.get("run_date", ""),
        "body": "\n".join(lines)[:4000],
        "items": [],  # Keep expert links in dedicated card rather than mixing into general top news
    }
