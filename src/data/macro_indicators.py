"""Fetch real-time & monthly macro anchors for Li Zhenyu and You Tinghao models.

Anchors fetched (100% free):
- US 10Y Treasury Yield (^TNX) & 20D change via yfinance
- US Dollar Index (DX-Y.NYB) & 20D change via yfinance
- Taiwan NDC Business Cycle Signal Light & Score via Google News TW RSS (+ YAML fallback)
- US ISM Manufacturing PMI via Google News US RSS (+ YAML fallback)
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import requests
import yaml
import yfinance as yf

logger = logging.getLogger("data.macro_indicators")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}

TW_LIGHT_RSS_URL = (
    "https://news.google.com/rss/search?"
    "q=%E5%9C%8B%E7%99%BC%E6%9C%83+%E6%99%AF%E6%B0%A3%E5%B0%8D%E7%AD%96%E4%BF%A1%E8%99%9F+%E7%87%88+when:45d"
    "&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
)
US_PMI_RSS_URL = (
    "https://news.google.com/rss/search?"
    "q=%22ISM+Manufacturing+PMI%22+when:45d&hl=en-US&gl=US&ceid=US:en"
)

LIGHT_ORDER = ("黃紅燈", "黃藍燈", "紅燈", "綠燈", "藍燈")


def _light_from_score(score: int) -> str:
    if score >= 38:
        return "紅燈"
    if score >= 32:
        return "黃紅燈"
    if score >= 23:
        return "綠燈"
    if score >= 17:
        return "黃藍燈"
    return "藍燈"


def parse_tw_business_cycle_headlines(titles: list[str]) -> dict[str, Any] | None:
    """Parse Taiwan NDC business cycle light, score, and streak from recent news headlines."""
    score_votes: list[int] = []
    light_votes: list[str] = []
    streak_note = ""
    month_note = ""

    for title in titles[:12]:
        m_score = re.search(r"(\d{2})\s*分", title)
        if m_score:
            sc = int(m_score.group(1))
            if 9 <= sc <= 45:
                score_votes.append(sc)
        for light in LIGHT_ORDER:
            if light in title:
                light_votes.append(light)
                break
        if not streak_note:
            m_st = re.search(r"(連\s*\d+\s*[紅綠藍黃]{1,2})", title)
            if m_st:
                streak_note = re.sub(r"\s+", "", m_st.group(1))
        if not month_note:
            m_mo = re.search(r"(\d{1,2})\s*月", title)
            if m_mo:
                mo = int(m_mo.group(1))
                if 1 <= mo <= 12:
                    month_note = f"{mo}月"

    if not score_votes and not light_votes:
        return None

    score = max(set(score_votes), key=score_votes.count) if score_votes else None
    light = _light_from_score(score) if score is not None else max(set(light_votes), key=light_votes.count)
    if score is None:
        score = {"紅燈": 39, "黃紅燈": 34, "綠燈": 27, "黃藍燈": 20, "藍燈": 14}.get(light, 27)
    return {
        "light": light,
        "score": score,
        "streak_note": streak_note,
        "period_hint": month_note,
        "source": "live_rss",
    }


def parse_us_ism_pmi_headlines(titles: list[str]) -> dict[str, Any] | None:
    """Parse latest US ISM Manufacturing PMI value from recent news headlines."""
    pmi_vals: list[float] = []
    month_hint = ""
    months = (
        "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    )
    for title in titles[:12]:
        if "ism" not in title.lower() or "pmi" not in title.lower():
            continue
        m_val = re.search(r"\b([3-6]\d\.\d)\b", title)
        if m_val:
            v = float(m_val.group(1))
            if 35.0 <= v <= 69.9:
                pmi_vals.append(v)
        if not month_hint:
            for mo in months:
                if mo.lower() in title.lower():
                    month_hint = mo[:3]
                    break
    if not pmi_vals:
        return None
    # Prefer the first/most common valid recent reading
    val = max(set(pmi_vals), key=pmi_vals.count)
    return {"value": round(val, 1), "period_hint": month_hint, "source": "live_rss"}


def _fetch_rss_titles(url: str, timeout: int = 12) -> list[str]:
    try:
        resp = requests.get(url, headers=HEADERS, timeout=timeout)
        resp.raise_for_status()
        root = ET.fromstring(resp.text)
        return [(n.findtext("title") or "").strip() for n in root.findall(".//item")[:15] if n.findtext("title")]
    except Exception as exc:
        logger.debug("Macro RSS fetch failed for %s: %s", url, exc)
        return []


def _fetch_yf_series_latest(symbol: str) -> tuple[float | None, float | None]:
    try:
        hist = yf.Ticker(symbol).history(period="2mo")
        if hist is None or hist.empty or "Close" not in hist.columns:
            return None, None
        closes = hist["Close"].dropna()
        if closes.empty:
            return None, None
        latest = float(closes.iloc[-1])
        prev_20 = float(closes.iloc[-min(21, len(closes))])
        diff = latest - prev_20
        return round(latest, 3), round(diff, 3)
    except Exception as exc:
        logger.debug("yfinance macro fetch failed for %s: %s", symbol, exc)
        return None, None


def compute_you_cycle_guidance(tw_light: str, tw_score: int, us_pmi: float, us_10y: float) -> dict[str, Any]:
    """Translate TW business cycle light & US ISM PMI into You Tinghao cycle scores and capital allocation."""
    tw_map = {
        "藍燈": {"score": 5.0, "allocation": "80%～90%", "stance": "景氣低谷積極佈局", "badge": "blue"},
        "黃藍燈": {"score": 4.5, "allocation": "70%～80%", "stance": "復甦初段偏多加碼", "badge": "cyan"},
        "綠燈": {"score": 3.5, "allocation": "60%～70%", "stance": "穩健擴張中性偏多", "badge": "green"},
        "黃紅燈": {"score": 2.5, "allocation": "45%～55%", "stance": "景氣偏熱逢高控管", "badge": "amber"},
        "紅燈": {"score": 2.0, "allocation": "35%～45%", "stance": "景氣過熱保守防禦", "badge": "red"},
    }
    tw_info = tw_map.get(tw_light, tw_map["綠燈"])

    if us_pmi < 47.0:
        us_info = {"score": 4.0, "allocation": "60%～70%", "stance": "製造業收縮末段分批承接", "badge": "cyan"}
    elif us_pmi < 50.5:
        us_info = {"score": 4.5, "allocation": "70%～80%", "stance": "榮枯線轉折偏多積極", "badge": "green"}
    elif us_pmi <= 54.5:
        us_info = {"score": 3.5, "allocation": "60%～70%", "stance": "溫和擴張順勢操作", "badge": "green"}
    elif us_pmi <= 57.5:
        us_info = {"score": 2.8, "allocation": "50%～60%", "stance": "高檔擴張留意通膨與利率", "badge": "amber"}
    else:
        us_info = {"score": 2.0, "allocation": "35%～45%", "stance": "製造業過熱保守控管水位", "badge": "red"}

    # High 10Y yield slightly trims aggressive risk appetite
    if us_10y >= 4.75:
        us_info = {**us_info, "score": max(1.5, round(us_info["score"] - 0.3, 1))}

    return {"tw": tw_info, "us": us_info}


def fetch_macro_indicators(config_path: Path | None = None) -> dict[str, Any]:
    """Fetch live US 10Y, DXY, Taiwan business cycle light, and US ISM PMI with YAML fallback."""
    fallback: dict[str, Any] = {
        "tw_business_cycle": {"period": "latest", "light": "紅燈", "score": 40, "streak_note": ""},
        "us_ism_pmi": {"period": "latest", "value": 55.4},
        "us_10y_yield_fallback": 4.86,
        "dxy_fallback": 105.9,
    }
    if config_path and config_path.exists():
        loaded = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        fallback.update(loaded)

    # 1. Live 10Y Treasury Yield & DXY
    y10, y10_chg = _fetch_yf_series_latest("^TNX")
    if y10 is None:
        y10 = float(fallback.get("us_10y_yield_fallback", 4.5))
        y10_chg = 0.0
        y10_src = "fallback"
    else:
        y10_src = "yfinance"

    dxy, dxy_chg = _fetch_yf_series_latest("DX-Y.NYB")
    if dxy is None:
        dxy = float(fallback.get("dxy_fallback", 105.0))
        dxy_chg = 0.0
        dxy_src = "fallback"
    else:
        dxy_src = "yfinance"

    # 2. Taiwan NDC business cycle light
    tw_fb = fallback.get("tw_business_cycle", {})
    tw_live = parse_tw_business_cycle_headlines(_fetch_rss_titles(TW_LIGHT_RSS_URL))
    if tw_live:
        tw_cycle = {
            "light": tw_live["light"],
            "score": tw_live["score"],
            "streak_note": tw_live.get("streak_note") or tw_fb.get("streak_note", ""),
            "period": tw_live.get("period_hint") or tw_fb.get("period", ""),
            "source": "live_rss",
        }
    else:
        tw_cycle = {
            "light": tw_fb.get("light", "綠燈"),
            "score": int(tw_fb.get("score", 27)),
            "streak_note": tw_fb.get("streak_note", ""),
            "period": tw_fb.get("period", ""),
            "source": "fallback",
        }

    # 3. US ISM Manufacturing PMI
    pmi_fb = fallback.get("us_ism_pmi", {})
    pmi_live = parse_us_ism_pmi_headlines(_fetch_rss_titles(US_PMI_RSS_URL))
    if pmi_live:
        us_pmi = {
            "value": pmi_live["value"],
            "period": pmi_live.get("period_hint") or pmi_fb.get("period", ""),
            "source": "live_rss",
        }
    else:
        us_pmi = {
            "value": float(pmi_fb.get("value", 50.0)),
            "period": pmi_fb.get("period", ""),
            "source": "fallback",
        }

    guidance = compute_you_cycle_guidance(
        tw_light=tw_cycle["light"],
        tw_score=tw_cycle["score"],
        us_pmi=us_pmi["value"],
        us_10y=y10,
    )

    result = {
        "us_10y_yield": round(y10, 2),
        "us_10y_change_20d_bps": round((y10_chg or 0.0) * 100.0, 0),
        "us_10y_source": y10_src,
        "dxy": round(dxy, 2),
        "dxy_change_20d": round(dxy_chg or 0.0, 2),
        "dxy_source": dxy_src,
        "tw_cycle": tw_cycle,
        "us_ism_pmi": us_pmi,
        "you_guidance": guidance,
    }
    logger.info(
        "Macro anchors ready: 10Y=%.2f%%, DXY=%.2f, TW=%s(%d分), US_PMI=%.1f",
        result["us_10y_yield"],
        result["dxy"],
        tw_cycle["light"],
        tw_cycle["score"],
        us_pmi["value"],
    )
    return result
