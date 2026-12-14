"""Technical indicator computation and dual-track (swing & core) scoring."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


def _clamp(val: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return float(max(lo, min(hi, val)))


def compute_technical_metrics(
    df: pd.DataFrame, benchmark_df: pd.DataFrame | None = None
) -> dict[str, Any] | None:
    """Compute technical indicators, support/resistance, and swing/core technical scores."""
    if df is None or len(df) < 30 or "Close" not in df.columns:
        return None

    work = df.copy().sort_index()
    close = work["Close"].astype(float)
    high = work["High"].astype(float) if "High" in work.columns else close
    low = work["Low"].astype(float) if "Low" in work.columns else close
    vol = work["Volume"].astype(float).fillna(0.0) if "Volume" in work.columns else pd.Series(0.0, index=work.index)

    last_close = float(close.iloc[-1])
    if not np.isfinite(last_close) or last_close <= 0:
        return None

    prev_close = float(close.iloc[-2]) if len(close) >= 2 else last_close
    change_1d_pct = ((last_close - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0
    ret_5d = ((last_close / float(close.iloc[-6]) - 1.0) * 100.0) if len(close) >= 6 and close.iloc[-6] > 0 else 0.0
    ret_20d = ((last_close / float(close.iloc[-21]) - 1.0) * 100.0) if len(close) >= 21 and close.iloc[-21] > 0 else 0.0
    ret_60d = ((last_close / float(close.iloc[-61]) - 1.0) * 100.0) if len(close) >= 61 and close.iloc[-61] > 0 else ret_20d

    # Moving averages
    ma5 = float(close.rolling(5).mean().iloc[-1])
    ma20_series = close.rolling(20).mean()
    ma20 = float(ma20_series.iloc[-1])
    ma20_slope = (
        ((ma20 / float(ma20_series.iloc[-6]) - 1.0) * 100.0)
        if len(ma20_series) >= 26 and pd.notna(ma20_series.iloc[-6]) and ma20_series.iloc[-6] > 0
        else 0.0
    )
    ma60 = float(close.rolling(60).mean().iloc[-1]) if len(close) >= 60 else ma20
    ma120 = float(close.rolling(120).mean().iloc[-1]) if len(close) >= 120 else ma60
    ma200 = float(close.rolling(200).mean().iloc[-1]) if len(close) >= 200 else ma120

    bias_20d = (last_close - ma20) / ma20 if ma20 > 0 else 0.0

    # RSI(14) Wilder-style EMA
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi_series = 100.0 - (100.0 / (1.0 + rs))
    rsi14 = float(rsi_series.iloc[-1]) if pd.notna(rsi_series.iloc[-1]) else 50.0

    # MACD (12, 26, 9)
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd_line = ema12 - ema26
    signal_line = macd_line.ewm(span=9, adjust=False).mean()
    macd_hist = macd_line - signal_line
    macd_val = float(macd_line.iloc[-1])
    macd_sig = float(signal_line.iloc[-1])
    macd_hist_now = float(macd_hist.iloc[-1])
    macd_hist_prev = float(macd_hist.iloc[-2]) if len(macd_hist) >= 2 else macd_hist_now
    macd_bullish = macd_val > macd_sig
    macd_turning_up = macd_hist_now > macd_hist_prev

    # Stochastic KD(9,3,3)
    low9 = low.rolling(9).min()
    high9 = high.rolling(9).max()
    rsv = ((close - low9) / (high9 - low9).replace(0, np.nan) * 100.0).fillna(50.0)
    k_val = 50.0
    d_val = 50.0
    k_prev = 50.0
    d_prev = 50.0
    for val in rsv.iloc[-30:]:
        k_prev, d_prev = k_val, d_val
        k_val = (2.0 / 3.0) * k_val + (1.0 / 3.0) * float(val)
        d_val = (2.0 / 3.0) * d_val + (1.0 / 3.0) * k_val
    kd_gold_cross = (k_prev <= d_prev) and (k_val > d_val)

    # Volume & RVOL
    vol_now = float(vol.iloc[-1])
    vol_ma20 = float(vol.rolling(20).mean().iloc[-1])
    rvol = (vol_now / vol_ma20) if vol_ma20 > 0 else 1.0
    avg_dollar_vol_20d = float((close * vol).rolling(20).mean().iloc[-1])

    # ATR(14) & Support / Resistance
    tr = pd.concat(
        [
            high - low,
            (high - close.shift(1)).abs(),
            (low - close.shift(1)).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr14 = float(tr.rolling(14).mean().iloc[-1])
    atr_pct = (atr14 / last_close * 100.0) if last_close > 0 and pd.notna(atr14) else 2.5

    recent_20_low = float(low.iloc[-20:].min())
    recent_20_high = float(high.iloc[-20:].max())
    recent_60_high = float(high.iloc[-min(60, len(high)) :].max())
    high_52w = float(high.iloc[-min(252, len(high)) :].max())
    dist_52w_high_pct = ((last_close - high_52w) / high_52w * 100.0) if high_52w > 0 else 0.0

    support_level = round(max(recent_20_low, ma20 - 0.5 * atr14) if last_close >= ma20 else recent_20_low, 2)
    resistance_level = round(max(recent_20_high, last_close + 1.5 * atr14), 2)
    stop_ref = round(max(0.01, last_close - 2.0 * atr14), 2)

    # Relative Strength vs Benchmark (20D & 60D excess return)
    rs_20d = 0.0
    rs_60d = 0.0
    if benchmark_df is not None and len(benchmark_df) >= 21 and "Close" in benchmark_df.columns:
        b_close = benchmark_df["Close"].astype(float)
        b_20 = (float(b_close.iloc[-1]) / float(b_close.iloc[-21]) - 1.0) * 100.0 if b_close.iloc[-21] > 0 else 0.0
        rs_20d = ret_20d - b_20
        if len(b_close) >= 61 and b_close.iloc[-61] > 0:
            b_60 = (float(b_close.iloc[-1]) / float(b_close.iloc[-61]) - 1.0) * 100.0
            rs_60d = ret_60d - b_60

    # --- Swing Technical Score (0-100): momentum, alignment, breakout, volume, RS ---
    swing = 30.0
    signals: list[str] = []

    if last_close > ma20:
        swing += 10.0
    if ma5 > ma20 > ma60:
        swing += 14.0
        signals.append("短中期均線多頭排列")
    elif last_close > ma20 and ma20_slope > 0:
        swing += 8.0
        signals.append("站穩上揚月線")
    if last_close > ma200:
        swing += 6.0

    # Momentum sweet spot (RSI 50-72 is strong without blow-off)
    if 52 <= rsi14 <= 72:
        swing += 10.0
    elif 40 <= rsi14 < 52 and macd_turning_up:
        swing += 7.0
        signals.append("RSI 回檔止穩轉強")
    elif rsi14 > 78:
        swing -= 8.0
        signals.append("RSI 過熱警示")
    elif rsi14 < 35:
        swing -= 5.0

    if macd_bullish and macd_turning_up:
        swing += 10.0
        signals.append("MACD 多頭擴張")
    elif macd_turning_up:
        swing += 5.0

    if kd_gold_cross and k_val < 65:
        swing += 6.0
        signals.append("KD 黃金交叉")

    # Volume confirmation
    if rvol >= 1.35 and change_1d_pct > 0:
        swing += 10.0
        signals.append(f"量增走強 ({rvol:.1f}x)")
    elif rvol >= 1.1 and change_1d_pct >= 0:
        swing += 5.0
    elif rvol >= 1.8 and change_1d_pct < -2.0:
        swing -= 10.0
        signals.append("帶量長黑賣壓")

    # Relative strength bonus
    if rs_20d > 5.0:
        swing += 8.0
        signals.append(f"強於大盤 (+{rs_20d:.1f}%)")
    elif rs_20d > 0:
        swing += 4.0
    elif rs_20d < -6.0:
        swing -= 6.0

    # Near 20D/60D breakout
    if last_close >= recent_20_high * 0.985 and rvol >= 1.1:
        swing += 6.0
        signals.append("逼近/突破 20 日新高")

    # Over-extension penalty
    if bias_20d > 0.15:
        swing -= 10.0
        signals.append(f"月線乖離偏大 (+{bias_20d*100:.1f}%)")

    swing_score = round(_clamp(swing), 1)

    # --- Core Technical Score (0-100): long-term uptrend & healthy entry zone ---
    core = 40.0
    if last_close > ma200:
        core += 18.0
    elif last_close > ma120:
        core += 10.0
    else:
        core -= 8.0

    if ma60 > ma200:
        core += 12.0
    if ma20 > ma60:
        core += 8.0

    # Healthy pullback / reasonable entry zone (not euphoric, not crashing)
    if -0.05 <= bias_20d <= 0.08:
        core += 12.0
    elif bias_20d > 0.15:
        core -= 8.0

    if 42 <= rsi14 <= 66:
        core += 10.0
    elif rsi14 > 76:
        core -= 6.0

    if rs_60d > 5.0:
        core += 8.0
    elif rs_60d > 0:
        core += 4.0
    elif rs_60d < -10.0:
        core -= 8.0

    core_score = round(_clamp(core), 1)

    return {
        "last_date": work.index[-1].strftime("%Y-%m-%d"),
        "close": round(last_close, 2),
        "change_1d_pct": round(change_1d_pct, 2),
        "ret_5d_pct": round(ret_5d, 2),
        "ret_20d_pct": round(ret_20d, 2),
        "ret_60d_pct": round(ret_60d, 2),
        "ma5": round(ma5, 2),
        "ma20": round(ma20, 2),
        "ma60": round(ma60, 2),
        "ma200": round(ma200, 2),
        "bias_20d_pct": round(bias_20d * 100.0, 2),
        "rsi14": round(rsi14, 1),
        "macd_bullish": bool(macd_bullish),
        "kd_k": round(k_val, 1),
        "kd_d": round(d_val, 1),
        "rvol": round(rvol, 2),
        "avg_dollar_vol_20d": round(avg_dollar_vol_20d, 0),
        "rs_20d_pct": round(rs_20d, 2),
        "rs_60d_pct": round(rs_60d, 2),
        "dist_52w_high_pct": round(dist_52w_high_pct, 2),
        "atr14": round(atr14, 2) if pd.notna(atr14) else 0.0,
        "atr_pct": round(atr_pct, 2),
        "support": support_level,
        "resistance": resistance_level,
        "stop_ref": stop_ref,
        "signals": signals[:4],
        "swing_tech_score": swing_score,
        "core_tech_score": core_score,
    }
