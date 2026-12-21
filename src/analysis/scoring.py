"""Dual-track (Swing & Core) scoring, filtering, and ranking engine."""

from __future__ import annotations

from typing import Any

from .chips import compute_tw_chips_metrics, compute_us_chips_metrics
from .fundamental import compute_fundamental_metrics
from .macro_schema import compute_macro_adjustment
from .technical import compute_technical_metrics


def _clamp(val: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return float(max(lo, min(hi, val)))


def evaluate_stock(
    stock_meta: dict[str, Any],
    price_df,
    benchmark_df,
    fund: dict[str, Any] | None,
    tw_chips_df,
    macro_ctx: dict[str, Any],
    sector_mapping: dict[str, dict[str, Any]],
    scoring_cfg: dict[str, Any],
    is_watchlist: bool = False,
    watchlist_note: str = "",
) -> dict[str, Any] | None:
    """Evaluate a single stock across Technical, Chips, Fundamental, and Macro dimensions."""
    market = stock_meta["market"]
    ticker = stock_meta["ticker"]
    name = stock_meta.get("name") or (fund or {}).get("name") or ticker
    sector = stock_meta.get("sector") or (fund or {}).get("sector") or ""
    sub_industry = stock_meta.get("sub_industry") or (fund or {}).get("industry") or ""

    tech = compute_technical_metrics(price_df, benchmark_df)
    if tech is None:
        return None

    rate_dir = (macro_ctx.get("market_regime") or {}).get("rate_direction", "neutral")
    fund_res = compute_fundamental_metrics(market, fund, rate_direction=rate_dir)
    if market == "TW":
        chips_res = compute_tw_chips_metrics(tw_chips_df, price_df)
    else:
        chips_res = compute_us_chips_metrics(fund)

    macro_swing = compute_macro_adjustment(
        ticker, market, sector, sub_industry, name, macro_ctx, sector_mapping, track="swing"
    )
    macro_core = compute_macro_adjustment(
        ticker, market, sector, sub_industry, name, macro_ctx, sector_mapping, track="core"
    )

    sw_w = scoring_cfg["swing"]["weights"]
    co_w = scoring_cfg["core"]["weights"]
    sw_f = scoring_cfg["swing"]["filters"]
    co_f = scoring_cfg["core"]["filters"]

    swing_raw = (
        sw_w["technical"] * tech["swing_tech_score"]
        + sw_w["chips"] * chips_res["chips_score"]
        + sw_w["fundamental"] * fund_res["fundamental_score"]
        + sw_w["macro_scale"] * macro_swing.score_delta
    )
    core_raw = (
        co_w["fundamental"] * fund_res["fundamental_score"]
        + co_w["technical"] * tech["core_tech_score"]
        + co_w["chips"] * chips_res["chips_score"]
        + co_w["macro_scale"] * macro_core.score_delta
    )

    swing_score = round(_clamp(swing_raw), 1)
    core_score = round(_clamp(core_raw), 1)

    # Track eligibility filters (watchlist stocks always stay evaluated & flagged)
    swing_pass = (
        tech["swing_tech_score"] >= sw_f.get("min_technical_score", 50)
        and fund_res["fundamental_score"] >= sw_f.get("min_fundamental_floor", 30)
        and (tech["bias_20d_pct"] / 100.0) <= sw_f.get("max_bias_20d", 0.18)
    )
    core_pass = (
        fund_res["fundamental_score"] >= co_f.get("min_fundamental_score", 55)
        and (not co_f.get("require_positive_eps", True) or fund_res["positive_eps"])
    )

    # Auto-generated baseline rationale (later enriched by Agent commentary if available)
    auto_reasons: list[str] = []
    if macro_swing.matched_themes:
        auto_reasons.append("宏觀主題：" + "、".join(macro_swing.matched_themes[:2]))
    if macro_swing.explicit_note:
        auto_reasons.append("簡報焦點：" + macro_swing.explicit_note)
    if tech["signals"]:
        auto_reasons.append("技術：" + "、".join(tech["signals"][:2]))
    if chips_res["signals"]:
        auto_reasons.append("籌碼：" + "、".join(chips_res["signals"][:2]))
    if fund_res["signals"]:
        auto_reasons.append("基本：" + "、".join(fund_res["signals"][:2]))

    risk_flags: list[str] = []
    if tech["bias_20d_pct"] > 12.0:
        risk_flags.append(f"20日乖離偏大 (+{tech['bias_20d_pct']:.1f}%)")
    if tech["rsi14"] > 75.0:
        risk_flags.append(f"RSI 過熱 ({tech['rsi14']:.0f})")
    if not fund_res["positive_eps"]:
        risk_flags.append("近期 EPS 為負")
    if macro_swing.score_delta < 0:
        risk_flags.append("屬簡報逆風族群")
    if macro_swing.explicit_sentiment == "watch_event":
        risk_flags.append("近期有重大財報／事件波動")

    return {
        "ticker": ticker,
        "code": stock_meta.get("code", ticker.split(".")[0]),
        "market": market,
        "name": name,
        "sector": sector or sub_industry or "未分類",
        "sub_industry": sub_industry,
        "exchange": stock_meta.get("exchange", ""),
        "is_watchlist": is_watchlist,
        "watchlist_note": watchlist_note,
        "swing_score": swing_score,
        "core_score": core_score,
        "swing_pass": bool(swing_pass),
        "core_pass": bool(core_pass),
        "scores": {
            "swing_tech": tech["swing_tech_score"],
            "core_tech": tech["core_tech_score"],
            "chips": chips_res["chips_score"],
            "fundamental": fund_res["fundamental_score"],
            "macro_swing": macro_swing.score_delta,
            "macro_core": macro_core.score_delta,
        },
        "macro": {
            "themes_swing": macro_swing.matched_themes,
            "themes_core": macro_core.matched_themes,
            "explicit_sentiment": macro_swing.explicit_sentiment,
            "explicit_note": macro_swing.explicit_note,
        },
        "technical": tech,
        "chips": chips_res,
        "fundamental": fund_res,
        "auto_summary": " ｜ ".join(auto_reasons),
        "risk_flags": risk_flags,
        "ai_commentary": "",
    }


def backcompute_recent_history(
    stock_meta: dict[str, Any],
    price_df,
    benchmark_df,
    fund: dict[str, Any] | None,
    tw_chips_df,
    macro_ctx: dict[str, Any],
    sector_mapping: dict[str, dict[str, Any]],
    scoring_cfg: dict[str, Any],
    macro_indicators: dict[str, Any],
    fm_weights: dict[str, Any] | None = None,
    lookback_days: int = 10,
) -> list[dict[str, Any]]:
    """Backcompute the last N trading days of technical/chips/composite/4-masters scores from cached history."""
    from src.analysis.four_masters import evaluate_four_masters

    if price_df is None or len(price_df) < 35:
        return []

    work = price_df.sort_index()
    total_rows = len(work)
    # Exclude the latest day (handled by live run) and walk back up to lookback_days prior trading days
    start_idx = max(30, total_rows - 1 - lookback_days)
    records: list[dict[str, Any]] = []

    for end_idx in range(start_idx, total_rows - 1):
        sub_price = work.iloc[: end_idx + 1]
        cutoff_dt = sub_price.index[-1]
        d_str = cutoff_dt.strftime("%Y-%m-%d")

        sub_bench = None
        if benchmark_df is not None and not benchmark_df.empty:
            sub_bench = benchmark_df[benchmark_df.index <= cutoff_dt]

        sub_chips = None
        if tw_chips_df is not None and not tw_chips_df.empty and "trade_date" in tw_chips_df.columns:
            sub_chips = tw_chips_df[tw_chips_df["trade_date"] <= d_str]

        ev = evaluate_stock(
            stock_meta=stock_meta,
            price_df=sub_price,
            benchmark_df=sub_bench,
            fund=fund,
            tw_chips_df=sub_chips,
            macro_ctx=macro_ctx,
            sector_mapping=sector_mapping,
            scoring_cfg=scoring_cfg,
        )
        if not ev:
            continue
        fm = evaluate_four_masters(ev, macro_indicators, weights_cfg=fm_weights)
        sc = ev["scores"]
        fm_sc = fm["scores"]
        records.append(
            {
                "d": d_str,
                "est": True,
                "close": ev["technical"]["close"],
                "swing": ev["swing_score"],
                "core": ev["core_score"],
                "sw_tech": sc["swing_tech"],
                "co_tech": sc["core_tech"],
                "chips": sc["chips"],
                "fund": sc["fundamental"],
                "mac_sw": sc["macro_swing"],
                "mac_co": sc["macro_core"],
                "fm_sw": fm["swing_confidence_pct"],
                "fm_co": fm["core_confidence_pct"],
                "b": fm_sc["buffett"],
                "l": fm_sc["livermore"],
                "z": fm_sc["li_zhenyu"],
                "y": fm_sc["you_tinghao"],
            }
        )
    return records

