"""Gemini REST API client for macro briefing extraction and qualitative stock commentary."""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

import requests

logger = logging.getLogger("cloud.gemini")

DEFAULT_MODELS = ["gemini-flash-latest", "gemini-flash-lite-latest", "gemini-2.5-flash"]
_DISCOVERED_MODELS_CACHE: list[str] | None = None

_SKIP_MODEL_KEYWORDS = (
    "embedding",
    "imagen",
    "veo",
    "tts",
    "audio",
    "image",
    "robotics",
    "computer-use",
    "aqa",
    "bisheng",
    "learnlm",
    "gemma",
    "deep-research",
    "omni",
    "live",
)


def discover_available_models(api_key: str, timeout: int = 20) -> list[str]:
    """Query Gemini API /v1beta/models to auto-select the newest live Flash models."""
    global _DISCOVERED_MODELS_CACHE
    if _DISCOVERED_MODELS_CACHE is not None:
        return list(_DISCOVERED_MODELS_CACHE)

    try:
        resp = requests.get(
            "https://generativelanguage.googleapis.com/v1beta/models",
            params={"key": api_key, "pageSize": 100},
            timeout=timeout,
        )
        resp.raise_for_status()
        models_raw = resp.json().get("models", [])
    except Exception as exc:
        logger.warning("Gemini model discovery failed (%s); using fallback list.", exc)
        return list(DEFAULT_MODELS)

    candidates: list[str] = []
    for m in models_raw:
        methods = m.get("supportedGenerationMethods") or []
        if "generateContent" not in methods:
            continue
        name = str(m.get("name", "")).replace("models/", "").strip()
        low = name.lower()
        if not low.startswith("gemini"):
            continue
        if any(bad in low for bad in _SKIP_MODEL_KEYWORDS):
            continue
        candidates.append(name)

    def _rank(name: str) -> tuple[int, str]:
        low = name.lower()
        if low == "gemini-flash-lite-latest":
            return (0, low)
        if low == "gemini-flash-latest":
            return (1, low)
        if "flash-lite" in low:
            return (2, low)
        if "flash" in low and "exp" not in low:
            return (3, low)
        if "pro" in low:
            return (4, low)
        return (5, low)

    # Sort within each tier descending by version, prioritizing fast/reliable free-tier flash-lite first
    candidates.sort(key=lambda n: (_rank(n)[0], [-ord(c) for c in n.lower()]))
    if candidates:
        selected: list[str] = []
        buckets: dict[int, list[str]] = {}
        for c in candidates:
            buckets.setdefault(_rank(c)[0], []).append(c)
        for tier, cap in ((0, 1), (1, 1), (2, 3), (3, 3), (4, 2)):
            selected.extend(buckets.get(tier, [])[:cap])
        _DISCOVERED_MODELS_CACHE = list(dict.fromkeys(selected))[:10]
        logger.info("Discovered live Gemini models: %s", _DISCOVERED_MODELS_CACHE)
        return list(_DISCOVERED_MODELS_CACHE)
    return list(DEFAULT_MODELS)


def _call_gemini_json(
    api_key: str,
    prompt: str,
    model_override: str | None = None,
    timeout: int = 45,
) -> dict[str, Any]:
    global _DISCOVERED_MODELS_CACHE
    models = [model_override] if model_override else discover_available_models(api_key)
    last_err: str = "no models tried"

    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.25,
                "responseMimeType": "application/json",
            },
        }
        for attempt in range(2):
            try:
                resp = requests.post(url, params={"key": api_key}, json=payload, timeout=timeout)
                if resp.status_code == 503 and attempt == 0:
                    logger.warning("Gemini %s returned 503 (busy), retrying in 4s...", model)
                    time.sleep(4)
                    continue
                if not resp.ok:
                    snippet = " ".join(resp.text.split())[:220]
                    last_err = f"{model} HTTP {resp.status_code}: {snippet}"
                    logger.warning("Gemini JSON call failed: %s", last_err)
                    break
                data = resp.json()
                text = data["candidates"][0]["content"]["parts"][0]["text"]
                logger.info("Gemini JSON call succeeded with model: %s", model)
                if _DISCOVERED_MODELS_CACHE and model in _DISCOVERED_MODELS_CACHE:
                    _DISCOVERED_MODELS_CACHE = [model] + [m for m in _DISCOVERED_MODELS_CACHE if m != model]
                return json.loads(text)
            except Exception as exc:
                last_err = f"{model}: {exc}"
                logger.warning("Gemini API call failed on model %s: %s", model, exc)
                break

    raise RuntimeError(f"All Gemini models failed ({last_err})")


def _call_gemini_text_with_search(
    api_key: str,
    prompt: str,
    model_override: str | None = None,
    timeout: int = 90,
) -> tuple[str, list[str]]:
    """Call Gemini REST API with native Google Search Grounding (returns text + citation titles)."""
    models = [model_override] if model_override else discover_available_models(api_key)
    last_err: str = "no models tried"

    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "tools": [{"google_search": {}}],
            "generationConfig": {
                "temperature": 0.3,
            },
        }
        try:
            resp = requests.post(url, params={"key": api_key}, json=payload, timeout=timeout)
            if not resp.ok:
                last_err = f"{model} HTTP {resp.status_code}: {resp.text[:250]}"
                logger.warning("Gemini Search Grounding failed: %s", last_err)
                continue
            data = resp.json()
            cand = data["candidates"][0]
            parts = cand.get("content", {}).get("parts", [])
            text = "\n".join(p.get("text", "") for p in parts if p.get("text")).strip()
            citations: list[str] = []
            gm = cand.get("groundingMetadata") or {}
            for chunk in gm.get("groundingChunks") or []:
                title = (chunk.get("web") or {}).get("title")
                if title and title not in citations:
                    citations.append(title)
            if text:
                logger.info("Gemini Search Grounding succeeded with model: %s", model)
                return text, citations[:8]
            last_err = f"{model}: empty text response"
        except Exception as exc:
            last_err = f"{model}: {exc}"
            logger.warning("Gemini Search Grounding failed on model %s: %s", model, exc)
            continue

    raise RuntimeError(f"All Gemini Search Grounding calls failed ({last_err})")


def research_daily_briefings_with_search(
    api_key: str,
    run_date: str,
) -> list[dict[str, str]]:
    """Use Gemini + Google Search Grounding to synthesize today's 3 market/geopolitical briefings."""
    prompt = f"""今天是台灣時間 {run_date}。請使用 Google 搜尋過去 24 至 48 小時的最新權威財經與國際新聞，為台美股投資研究撰寫一份精簡但具深度的三大主軸簡報（一律以**繁體中文**輸出）：

【一、國際地緣政治、全球央行與美股焦點】
※ 新聞來源要求：請**優先以英文／國外一手權威媒體**為主（例如 Reuters、Bloomberg、WSJ、Financial Times、CNBC、AP News、Barron's、MarketWatch 等），避免僅引用二手中文轉譯。
- 最新地緣政治衝突、能源／航運動態與貿易關稅政策
- 聯準會與主要央行利率訊號、美債殖利率、通膨數據（CPI/PPI/就業）
- 美股主要指數表現、強弱勢類股、以及未來 5 天即將登場的重磅財報或事件

【二、台灣政經、台股盤勢與台海動態】
※ 新聞來源要求：可結合台灣權威財經媒體（中央社、經濟日報、工商時報、鉅亨網）及外媒台海／台灣報導（Reuters、Focus Taiwan、Taipei Times）。
- 台股加權指數與櫃買指數最新走勢、外資與投信動向、領漲與領跌族群
- 台灣央行利率／匯率動態與台海安全／國防軍工相關焦點新聞

【三、前瞻科技、AI 與半導體／資安產業焦點】
※ 新聞來源要求：請**優先以英文／國外一手科技、半導體與資安專業媒體**為主（例如 TechCrunch、The Information、The Hacker News、BleepingComputer、EE Times、Tom's Hardware、Ars Technica、SemiAnalysis、CISA 公告等）。
- AI 模型、資料中心資本支出、半導體／記憶體、資安漏洞與防護、邊緣 AI、機器人或低軌衛星最新動態與具體受惠／承壓個股

請列出具體事件、關鍵數據、新聞來源名稱，以及涉及的重點台美股代號或公司名稱。"""

    model_override = os.environ.get("GEMINI_MODEL") or None
    text, citations = _call_gemini_text_with_search(api_key, prompt, model_override=model_override)
    logger.info("Gemini Google Search synthesized live briefing (%d chars, %d citations)", len(text), len(citations))
    src_note = f"（引用來源：{', '.join(citations[:4])}）" if citations else ""
    return [
        {
            "marker": "【雲端即時簡報】",
            "subject": f"【Gemini 即時連網簡報】{run_date} 台美股、地緣政治與前瞻科技分析{src_note}",
            "date": run_date,
            "body": text[:14000],
        }
    ]


def extract_macro_context_with_gemini(
    api_key: str,
    briefings: list[dict[str, str]],
    valid_themes: dict[str, dict[str, Any]],
    run_date: str,
) -> dict[str, Any]:
    """Use Gemini API to convert raw Gmail briefings into structured macro_context.json."""
    theme_catalog = [
        {"theme": k, "label": v.get("label", k)}
        for k, v in valid_themes.items()
    ]
    briefing_text = "\n\n---\n\n".join(
        f"標題：{b['subject']}\n日期：{b['date']}\n內容：\n{b['body']}"
        for b in briefings
    )

    prompt = f"""你是專業的台美股宏觀策略與量化分析師。請閱讀以下最新的每日新聞深度簡報，萃取出結構化的 JSON 供量化選股引擎使用（日期：{run_date}）。

可用的主題鍵名（theme 欄位必須嚴格從以下清單挑選）：
{json.dumps(theme_catalog, ensure_ascii=False)}

請嚴格輸出以下 JSON 結構（繁體中文，不要有多餘文字）：
{{
  "date": "{run_date}",
  "sources": ["簡報標題1", "簡報標題2"],
  "market_regime": {{
    "us_stance": "risk_on | neutral | cautious_quality_rotation | defensive",
    "tw_stance": "bullish | neutral | divergent_large_cap | defensive",
    "rate_direction": "hawkish | neutral | dovish",
    "key_summary": "100-160字總結今日總經、央行利率、地緣政治與資金輪動核心主軸"
  }},
  "theme_adjustments": [
    {{
      "theme": "必須是上方清單中的 theme key",
      "label": "中文標籤",
      "direction": "tailwind 或 headwind",
      "score_delta": 介於 -10 到 +10 的整數（順風為正、逆風為負）,
      "reason": "精簡說明簡報中的具體催化或利空原因"
    }}
  ],
  "explicit_tickers": [
    {{
      "ticker": "台股請用如 2330.TW，美股用如 NVDA",
      "sentiment": "positive | negative | neutral | watch_event",
      "note": "簡報中對該股的具體事件或財報提醒"
    }}
  ],
  "upcoming_events": [
    "未來5個交易日內的重要宏觀數據、央行會議、重大財報或地緣事件"
  ],
  "expert_summaries": {{
    "li_zhenyu": "若簡報中含李鎮宇今日最新公開觀點，請用 40-85 字精煉彙整其對總經/利率/股市的重點看法；若無則填寫空字串 \"\"",
    "you_tinghao": "若簡報中含游庭皓今日最新公開觀點，請用 40-85 字精煉彙整其對景氣/盤勢/籌碼的重點看法；若無則填寫空字串 \"\""
  }}
}}

=== 每日簡報原文 ===
{briefing_text}
"""
    model_override = os.environ.get("GEMINI_MODEL") or None
    result = _call_gemini_json(api_key, prompt, model_override=model_override)
    result.setdefault("date", run_date)
    if not result.get("sources"):
        result["sources"] = [b["subject"] for b in briefings]
    return result


def generate_commentary_with_gemini(
    api_key: str,
    report_data: dict[str, Any],
) -> dict[str, Any]:
    """Use Gemini API to write Traditional Chinese executive overview & stock commentaries."""
    # Build compact digest of watchlist + top 10 per track for commentary & 4-masters one-liners
    compact_stocks: dict[str, dict[str, Any]] = {}
    for bucket in ("watchlist", "tw_swing", "tw_core", "us_swing", "us_core"):
        limit = 20 if bucket == "watchlist" else 10
        for s in (report_data.get(bucket) or [])[:limit]:
            t = s["ticker"]
            if t in compact_stocks:
                continue
            fm = s.get("four_masters") or {}
            compact_stocks[t] = {
                "ticker": t,
                "name": s["name"],
                "market": s["market"],
                "sector": s["sector"],
                "is_watchlist": s["is_watchlist"],
                "close": s["technical"]["close"],
                "change_1d_pct": s["technical"]["change_1d_pct"],
                "swing_score": s["swing_score"],
                "core_score": s["core_score"],
                "scores": s["scores"],
                "support": s["technical"]["support"],
                "resistance": s["technical"]["resistance"],
                "rsi14": s["technical"]["rsi14"],
                "auto_summary": s["auto_summary"],
                "risk_flags": s["risk_flags"],
                "four_masters_scores": fm.get("scores"),
                "stage_tag": fm.get("stage_tag"),
            }

    prompt = f"""你是專業的台美股投資研究顧問。請依據今日（{report_data.get('run_date')}）的宏觀脈絡、總經定錨（10Y美債/台灣景氣燈號/美國ISM PMI）與以下量化篩選及四專家（巴菲特/李佛摩/李鎮宇/游庭皓）評分結果，以**繁體中文**撰寫精煉且具風控意識的總覽與個股點評。

宏觀脈絡與總經指標：
{json.dumps({'macro': report_data.get('macro', {}), 'indicators': report_data.get('macro_indicators', {})}, ensure_ascii=False)}

入選與追蹤標的數據：
{json.dumps(list(compact_stocks.values()), ensure_ascii=False)}

請嚴格輸出以下 JSON 結構：
{{
  "executive_overview": "150-220字，分點說明今日市場主軸、短線波段操作建議、中長線配置方向與風險事件提醒",
  "stock_commentaries": {{
    "TICKER（例如 2330.TW 或 GOOGL）": "55-85字白話深度解讀：以【一句定位】開頭，結合技術支撐/壓力、籌碼/基本面亮點與風險觀察點"
  }},
  "masters_one_liners": {{
    "TICKER（例如 2330.TW 或 GOOGL）": "35-60字四專家一句話綜合點評：精準點出巴菲特、李佛摩、李鎮宇、游庭皓最一致的共識亮點，或彼此衝突的最大風險"
  }}
}}
請務必為上述清單中的每一檔 ticker 都撰寫 stock_commentaries 與 masters_one_liners。"""

    model_override = os.environ.get("GEMINI_MODEL") or None
    return _call_gemini_json(api_key, prompt, model_override=model_override)
