"""Macro briefing schema & theme-to-stock adjustment resolver."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class MacroAdjustmentResult:
    score_delta: float = 0.0
    matched_themes: list[str] = field(default_factory=list)
    explicit_note: str = ""
    explicit_sentiment: str = ""


def load_macro_context(path: str | Path | None) -> dict[str, Any]:
    """Load structured macro_context.json extracted from Gmail daily briefings."""
    default = {
        "date": "",
        "sources": [],
        "market_regime": {
            "us_stance": "neutral",
            "tw_stance": "neutral",
            "rate_direction": "neutral",
            "key_summary": "未提供每日簡報宏觀脈絡，採用中性權重進行純量化篩選。",
        },
        "theme_adjustments": [],
        "explicit_tickers": [],
        "upcoming_events": [],
    }
    if not path:
        return default
    p = Path(path)
    if not p.exists():
        return default
    raw = json.loads(p.read_text(encoding="utf-8"))
    merged = {**default, **raw}
    merged["market_regime"] = {**default["market_regime"], **(raw.get("market_regime") or {})}
    return merged


def load_sector_mapping(path: str | Path) -> dict[str, dict[str, Any]]:
    p = Path(path)
    if not p.exists():
        return {}
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return data.get("themes", {}) or {}


def extract_explicit_tickers(macro_ctx: dict[str, Any]) -> tuple[set[str], set[str]]:
    """Return (tw_codes, us_tickers) explicitly mentioned in the daily briefings."""
    tw_codes: set[str] = set()
    us_tickers: set[str] = set()
    for item in macro_ctx.get("explicit_tickers", []) or []:
        t = str(item.get("ticker", "")).strip().upper()
        if not t:
            continue
        if t.endswith(".TW") or t.endswith(".TWO") or t[:1].isdigit():
            tw_codes.add(t.split(".")[0])
        else:
            us_tickers.add(t.replace(".", "-"))
    return tw_codes, us_tickers


def compute_macro_adjustment(
    ticker: str,
    market: str,
    sector: str,
    sub_industry: str,
    name: str,
    macro_ctx: dict[str, Any],
    sector_mapping: dict[str, dict[str, Any]],
    track: str = "swing",
) -> MacroAdjustmentResult:
    """Match a stock against briefing themes and explicit mentions to compute score delta."""
    res = MacroAdjustmentResult()
    total_delta = 0.0

    sector_l = (sector or "").lower()
    sub_l = (sub_industry or "").lower()
    name_l = (name or "").lower()
    ticker_u = ticker.upper()
    code_u = ticker_u.split(".")[0]

    # 1. Theme matching via sector_mapping.yaml
    for adj in macro_ctx.get("theme_adjustments", []) or []:
        theme_key = str(adj.get("theme", "")).strip()
        delta = float(adj.get("score_delta", 0) or 0)
        if not theme_key or delta == 0:
            continue

        cfg = sector_mapping.get(theme_key, {})
        label = cfg.get("label") or adj.get("label") or theme_key
        theme_tickers = {str(x).upper() for x in (cfg.get("tickers") or [])}
        us_sectors = [str(x).lower() for x in (cfg.get("us_sectors") or [])]
        tw_keywords = [str(x).lower() for x in (cfg.get("tw_keywords") or [])]

        matched = False
        if ticker_u in theme_tickers or code_u in theme_tickers:
            matched = True
        elif market == "US":
            if any(s in sector_l or s in sub_l for s in us_sectors if s):
                matched = True
        elif market == "TW":
            if any(k in sector_l or k in sub_l or k in name_l for k in tw_keywords if k):
                matched = True

        if matched:
            # Core track slightly dampens short-term tactical swings unless structural
            weight = 0.85 if track == "core" else 1.0
            applied = round(delta * weight, 1)
            total_delta += applied
            sign = "+" if applied > 0 else ""
            res.matched_themes.append(f"{label} ({sign}{applied:.0f})")

    # 2. Explicit ticker mention from Gmail briefings
    for item in macro_ctx.get("explicit_tickers", []) or []:
        t_raw = str(item.get("ticker", "")).strip().upper()
        t_code = t_raw.split(".")[0]
        if t_raw == ticker_u or (market == "TW" and t_code == code_u) or (market == "US" and t_raw.replace(".", "-") == ticker_u):
            sent = str(item.get("sentiment", "neutral")).lower()
            note = str(item.get("note", "")).strip()
            res.explicit_sentiment = sent
            res.explicit_note = note
            if sent == "positive":
                total_delta += 5.0
            elif sent == "negative":
                total_delta -= 6.0
            elif sent == "watch_event":
                # Upcoming earnings/catalyst: neutral delta, flagged clearly in note
                total_delta += 0.0
            break

    # Clamp total macro adjustment to [-15, +15] so macro enhances rather than overrides math
    res.score_delta = round(max(-15.0, min(15.0, total_delta)), 2)
    return res
