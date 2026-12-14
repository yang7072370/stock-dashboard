"""Gemini REST API client for macro briefing extraction and qualitative stock commentary."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import requests

logger = logging.getLogger("cloud.gemini")

DEFAULT_MODELS = ["gemini-2.5-flash", "gemini-2.0-flash"]


def _call_gemini_json(
    api_key: str,
    prompt: str,
    model_override: str | None = None,
    timeout: int = 90,
) -> dict[str, Any]:
    models = [model_override] if model_override else list(DEFAULT_MODELS)
    last_err: Exception | None = None

    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.25,
                "responseMimeType": "application/json",
            },
        }
        try:
            resp = requests.post(url, params={"key": api_key}, json=payload, timeout=timeout)
            if resp.status_code == 404:
                continue
            resp.raise_for_status()
            data = resp.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(text)
        except Exception as exc:
            last_err = exc
            logger.warning("Gemini API call failed on model %s: %s", model, exc)
            continue

    raise RuntimeError(f"All Gemini models failed: {last_err}")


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
  ]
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
    # Build compact digest of watchlist + top 6 per track to stay concise and accurate
    compact_stocks: dict[str, dict[str, Any]] = {}
    for bucket in ("watchlist", "tw_swing", "tw_core", "us_swing", "us_core"):
        limit = 20 if bucket == "watchlist" else 6
        for s in (report_data.get(bucket) or [])[:limit]:
            t = s["ticker"]
            if t in compact_stocks:
                continue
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
            }

    prompt = f"""你是專業的台美股投資研究顧問。請依據今日（{report_data.get('run_date')}）的宏觀脈絡與以下量化篩選結果，以**繁體中文**撰寫精煉、有洞察力且具風控意識的總覽與個股解讀。

宏觀脈絡：
{json.dumps(report_data.get('macro', {}), ensure_ascii=False)}

入選與追蹤標的數據：
{json.dumps(list(compact_stocks.values()), ensure_ascii=False)}

請嚴格輸出以下 JSON 結構：
{{
  "executive_overview": "150-220字，分點說明今日市場主軸、短線波段操作建議、中長線配置方向與風險事件提醒",
  "stock_commentaries": {{
    "TICKER（例如 2330.TW 或 GOOGL）": "60-95字白話深度解讀：以【一句定位】開頭，結合該股的技術支撐/壓力、籌碼/基本面亮點、與今日簡報之關聯，並點出操作風險或觀察點"
  }}
}}
請務必為上述清單中的每一檔 ticker 都撰寫 stock_commentaries。"""

    model_override = os.environ.get("GEMINI_MODEL") or None
    return _call_gemini_json(api_key, prompt, model_override=model_override)
