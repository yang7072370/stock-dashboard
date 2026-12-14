"""Chips / Institutional flow & positioning scoring for TW and US markets."""

from __future__ import annotations

from typing import Any

import pandas as pd


def _clamp(val: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return float(max(lo, min(hi, val)))


def _consecutive_positive(series: pd.Series) -> int:
    streak = 0
    for val in reversed(series.tolist()):
        if val is not None and float(val) > 0:
            streak += 1
        else:
            break
    return streak


def compute_tw_chips_metrics(
    chips_df: pd.DataFrame, price_df: pd.DataFrame | None = None
) -> dict[str, Any]:
    """Score Taiwan institutional flows (Foreign, Trust, Dealer) & margin/short activity."""
    if chips_df is None or chips_df.empty:
        return {
            "has_data": False,
            "chips_score": 50.0,
            "foreign_5d_lots": 0,
            "trust_5d_lots": 0,
            "inst_5d_lots": 0,
            "foreign_streak": 0,
            "trust_streak": 0,
            "signals": ["尚無法人籌碼明細"],
        }

    recent5 = chips_df.tail(5)
    recent10 = chips_df.tail(10)

    foreign_5d = float(recent5["foreign_net"].fillna(0).sum())
    trust_5d = float(recent5["trust_net"].fillna(0).sum())
    dealer_5d = float(recent5["dealer_net"].fillna(0).sum())
    total_5d = float(recent5["total_inst_net"].fillna(0).sum())
    total_10d = float(recent10["total_inst_net"].fillna(0).sum())

    foreign_streak = _consecutive_positive(chips_df["foreign_net"].fillna(0))
    trust_streak = _consecutive_positive(chips_df["trust_net"].fillna(0))

    # Institutional net buy as % of 5D trading volume
    vol_5d = 0.0
    if price_df is not None and not price_df.empty and "Volume" in price_df.columns:
        vol_5d = float(price_df["Volume"].tail(5).fillna(0).sum())
    inst_vol_ratio_pct = (total_5d / vol_5d * 100.0) if vol_5d > 0 else 0.0

    # Margin & short balance changes (latest available)
    margin_chg_5d = None
    short_ratio_pct = None
    if "margin_change" in recent5.columns and recent5["margin_change"].notna().any():
        margin_chg_5d = float(recent5["margin_change"].fillna(0).sum())
    if (
        "margin_balance" in chips_df.columns
        and "short_balance" in chips_df.columns
        and chips_df["margin_balance"].notna().any()
    ):
        last_m = float(chips_df["margin_balance"].dropna().iloc[-1])
        last_s = float(chips_df["short_balance"].dropna().iloc[-1]) if chips_df["short_balance"].notna().any() else 0.0
        if last_m > 0:
            short_ratio_pct = round((last_s / last_m) * 100.0, 1)

    score = 50.0
    signals: list[str] = []

    # 1. Total institutional flow relative to volume
    if inst_vol_ratio_pct >= 12.0:
        score += 18.0
        signals.append(f"5日法人強吸籌 (佔量 {inst_vol_ratio_pct:.1f}%)")
    elif inst_vol_ratio_pct >= 5.0:
        score += 12.0
        signals.append(f"5日法人偏多買超")
    elif inst_vol_ratio_pct > 0:
        score += 5.0
    elif inst_vol_ratio_pct <= -12.0:
        score -= 18.0
        signals.append("法人大幅調節賣超")
    elif inst_vol_ratio_pct <= -5.0:
        score -= 10.0

    # 2. Both Foreign & Trust buying simultaneously ("土洋合買")
    if foreign_5d > 0 and trust_5d > 0:
        score += 12.0
        signals.append("外資投信土洋合買")
    elif foreign_5d < 0 and trust_5d < 0:
        score -= 10.0

    # 3. Streaks
    if trust_streak >= 3:
        score += min(12.0, trust_streak * 2.5)
        signals.append(f"投信連買 {trust_streak} 日")
    if foreign_streak >= 3:
        score += min(10.0, foreign_streak * 2.0)
        signals.append(f"外資連買 {foreign_streak} 日")

    # 4. 10D continuity
    if total_10d > 0 and total_5d > 0:
        score += 5.0
    elif total_10d < 0 and total_5d < 0:
        score -= 5.0

    # 5. Margin divergence (retail piling in while institutions dump)
    if margin_chg_5d is not None:
        if margin_chg_5d > 500 and total_5d < 0:
            score -= 8.0
            signals.append("融資增、法人賣（籌碼轉凌亂）")
        elif margin_chg_5d < -300 and total_5d > 0:
            score += 6.0
            signals.append("融資減、法人接（籌碼沈澱）")

    if short_ratio_pct is not None and short_ratio_pct >= 15.0 and total_5d > 0:
        score += 5.0
        signals.append(f"券資比高 ({short_ratio_pct:.1f}%) 具軋空題材")

    return {
        "has_data": True,
        "chips_score": round(_clamp(score), 1),
        "foreign_5d_lots": int(round(foreign_5d / 1000.0)),
        "trust_5d_lots": int(round(trust_5d / 1000.0)),
        "dealer_5d_lots": int(round(dealer_5d / 1000.0)),
        "inst_5d_lots": int(round(total_5d / 1000.0)),
        "inst_vol_ratio_pct": round(inst_vol_ratio_pct, 1),
        "foreign_streak": foreign_streak,
        "trust_streak": trust_streak,
        "short_ratio_pct": short_ratio_pct,
        "signals": signals[:4],
    }


def compute_us_chips_metrics(fund: dict[str, Any] | None) -> dict[str, Any]:
    """Score US institutional positioning, insider activity, short interest, & analyst consensus."""
    if not fund:
        return {
            "has_data": False,
            "chips_score": 50.0,
            "inst_ownership_pct": None,
            "short_pct_float": None,
            "target_upside_pct": None,
            "signals": ["使用預設中性籌碼評分"],
        }

    inst_pct = fund.get("inst_ownership_pct")
    short_pct = fund.get("short_pct_float")
    insider_net = fund.get("insider_net_buys", 0) or 0
    rec_mean = fund.get("recommendation_mean")  # 1.0=Strong Buy, 2.0=Buy, 3.0=Hold
    upside = fund.get("target_upside_pct")
    analyst_cnt = fund.get("analyst_count") or 0

    score = 50.0
    signals: list[str] = []

    # 1. Institutional sponsorship
    if inst_pct is not None:
        if 60.0 <= inst_pct <= 95.0:
            score += 12.0
            signals.append(f"機構持股穩健 ({inst_pct:.0f}%)")
        elif inst_pct > 95.0:
            score += 8.0
        elif inst_pct >= 40.0:
            score += 4.0
        else:
            score -= 6.0

    # 2. Analyst consensus (when meaningful coverage exists)
    if rec_mean is not None and analyst_cnt >= 5:
        if rec_mean <= 1.8:
            score += 14.0
            signals.append(f"華爾街共識強力買進 ({rec_mean:.2f})")
        elif rec_mean <= 2.3:
            score += 8.0
            signals.append(f"分析師偏多買進 ({rec_mean:.2f})")
        elif rec_mean >= 3.2:
            score -= 10.0
            signals.append(f"分析師評級偏弱 ({rec_mean:.2f})")

    # 3. Target price implied upside
    if upside is not None:
        if 10.0 <= upside <= 40.0:
            score += 10.0
            signals.append(f"目標價潛在空間 +{upside:.1f}%")
        elif upside > 40.0:
            score += 6.0
            signals.append(f"目標價折價幅度大 (+{upside:.1f}%)")
        elif upside < -10.0:
            score -= 8.0

    # 4. Short interest
    if short_pct is not None:
        if short_pct <= 3.0:
            score += 6.0
        elif short_pct >= 12.0:
            score -= 8.0
            signals.append(f"放空比例偏高 ({short_pct:.1f}%)")
        elif short_pct >= 7.0:
            score -= 3.0

    # 5. Insider transactions
    if insider_net >= 2:
        score += 10.0
        signals.append("近期內部人淨買進")
    elif insider_net <= -6:
        score -= 5.0
        signals.append("近期內部人密集申報減持")

    return {
        "has_data": True,
        "chips_score": round(_clamp(score), 1),
        "inst_ownership_pct": inst_pct,
        "short_pct_float": short_pct,
        "recommendation_mean": rec_mean,
        "target_upside_pct": upside,
        "insider_net_buys": insider_net,
        "signals": signals[:4],
    }
