"""Four Investment Masters evaluation engine (Buffett, Livermore, Li Zhenyu, You Tinghao)."""

from __future__ import annotations

from typing import Any


DEFAULT_FOUR_MASTERS_WEIGHTS = {
    "swing_weights": {"buffett": 0.10, "livermore": 0.45, "li_zhenyu": 0.20, "you_tinghao": 0.25},
    "core_weights": {"buffett": 0.35, "livermore": 0.15, "li_zhenyu": 0.30, "you_tinghao": 0.20},
}


def _clamp_star(val: float) -> float:
    """Clamp to 1.0 .. 5.0 rounded to 0.5 increments for crisp UI display."""
    clamped = max(1.0, min(5.0, val))
    return round(clamped * 2.0) / 2.0


def _fmt_price(val: float, market: str) -> str:
    if val >= 1000:
        return f"{val:,.0f}" if market == "TW" else f"{val:,.2f}"
    if val >= 100:
        return f"{val:.1f}" if market == "TW" else f"{val:.2f}"
    return f"{val:.2f}"


def evaluate_four_masters(
    stock: dict[str, Any],
    macro_indicators: dict[str, Any],
    weights_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute 4-master scores (1-5), weighted confidence %, entry/stop/target, and summary."""
    w_cfg = weights_cfg or DEFAULT_FOUR_MASTERS_WEIGHTS
    sw_w = w_cfg.get("swing_weights", DEFAULT_FOUR_MASTERS_WEIGHTS["swing_weights"])
    co_w = w_cfg.get("core_weights", DEFAULT_FOUR_MASTERS_WEIGHTS["core_weights"])

    market = stock.get("market", "US")
    tech = stock.get("technical") or {}
    chips = stock.get("chips") or {}
    fund_wrap = stock.get("fundamental") or {}
    fund = fund_wrap.get("summary") or {}
    scores = stock.get("scores") or {}

    close = float(tech.get("close") or 0.0)
    ma20 = float(tech.get("ma20") or close)
    ma60 = float(tech.get("ma60") or ma20)
    ma200 = float(tech.get("ma200") or ma60)
    atr14 = float(tech.get("atr14") or (close * 0.025))
    support = float(tech.get("support") or (close * 0.94))
    resistance = float(tech.get("resistance") or (close * 1.08))
    rsi14 = float(tech.get("rsi14") or 50.0)
    rvol = float(tech.get("rvol") or 1.0)
    rs_20d = float(tech.get("rs_20d_pct") or 0.0)
    bias_20d = float(tech.get("bias_20d_pct") or 0.0)
    atr_pct = float(tech.get("atr_pct") or 2.5)

    fund_score = float(scores.get("fundamental") or 50.0)
    swing_tech = float(scores.get("swing_tech") or 50.0)
    chips_score = float(scores.get("chips") or 50.0)
    macro_delta = float(scores.get("macro_swing") or 0.0)

    pe = fund.get("forward_pe") or fund.get("pe")
    pb = fund.get("pb")
    roe = fund.get("roe")
    op_margin = fund.get("operating_margin")
    fcf_yield = fund.get("fcf_yield")
    rev_yoy = fund.get("rev_yoy")
    earn_g = fund.get("earnings_growth")
    dte = fund.get("debt_to_equity")
    div_y = fund.get("dividend_yield")

    us_10y = float(macro_indicators.get("us_10y_yield", 4.5))
    tw_cycle = macro_indicators.get("tw_cycle") or {"light": "綠燈", "score": 27}
    us_pmi = macro_indicators.get("us_ism_pmi") or {"value": 52.0}
    you_guidance = (macro_indicators.get("you_guidance") or {}).get(
        "tw" if market == "TW" else "us",
        {"score": 3.0, "allocation": "50%～60%", "stance": "中性觀察"},
    )

    # =========================================================================
    # 1. 巴菲特 (Warren Buffett): 護城河、ROE/利潤率、自由現金流、估值安全邊際
    # =========================================================================
    b_raw = 2.0 + (fund_score - 45.0) / 22.0
    b_notes: list[str] = []
    if roe is not None and roe >= 18.0:
        b_raw += 0.5
        b_notes.append(f"ROE 達 {roe:.1f}% 具護城河")
    elif op_margin is not None and op_margin >= 18.0:
        b_raw += 0.4
        b_notes.append(f"營業利益率 {op_margin:.1f}% 獲利紮實")

    if fcf_yield is not None:
        if fcf_yield >= 3.5:
            b_raw += 0.4
            b_notes.append(f"自由現金流充沛 ({fcf_yield:.1f}%)")
        elif fcf_yield < 0:
            b_raw -= 0.7
            b_notes.append("自由現金流為負")

    if pe is not None and pe > 0:
        if pe <= 20.0:
            b_raw += 0.5
            b_notes.append(f"估值具安全邊際 (PE {pe:.1f}x)")
        elif pe <= 30.0:
            b_notes.append(f"估值中性 (PE {pe:.1f}x)")
        elif pe >= 50.0:
            b_raw -= 0.9
            b_notes.append(f"本益比偏高 ({pe:.1f}x)，缺乏安全邊際")
    if rev_yoy is not None and rev_yoy >= 15.0:
        b_notes.append(f"營收成長 +{rev_yoy:.1f}%")
    if not b_notes:
        b_notes.append("基本面指標中性，待觀察長期獲利穩定度")
    buffett_score = _clamp_star(b_raw)
    buffett_reason = "；".join(b_notes[:2])

    # =========================================================================
    # 2. Edwin Lefèvre / 李佛摩: 關鍵點突破、20MA/60MA 支撐、量價籌碼動能
    # =========================================================================
    l_raw = 1.5 + (swing_tech * 0.65 + chips_score * 0.35 - 35.0) / 17.5
    l_notes: list[str] = []
    above_ma20 = close >= ma20
    bull_align = close >= ma20 >= ma60
    near_pivot = resistance > 0 and close >= resistance * 0.975

    if bull_align:
        l_raw += 0.3
        l_notes.append("站穩 20MA/60MA 多頭結構")
    elif above_ma20:
        l_notes.append("站上月線支撐")
    else:
        l_raw -= 0.6
        l_notes.append("尚未重返月線，關鍵點未確認")

    if near_pivot and rvol >= 1.15:
        l_raw += 0.4
        l_notes.append(f"逼近/帶量挑戰關鍵點 ({rvol:.1f}x)")
    elif rs_20d >= 5.0:
        l_notes.append(f"相對大盤強勢 (+{rs_20d:.1f}%)")

    if bias_20d > 14.0:
        l_raw -= 0.5
        l_notes.append(f"月線乖離偏大 (+{bias_20d:.1f}%)，防短線震盪")
    elif chips_score >= 75.0:
        l_notes.append("法人／機構籌碼集中")
    livermore_score = _clamp_star(l_raw)
    livermore_reason = "；".join(l_notes[:2])

    # =========================================================================
    # 3. 李鎮宇: 利率/美元敏感度、EPS成長 vs 資金成本 (10Y美債)、獲利推動 vs 估值修正
    # =========================================================================
    z_raw = 2.8
    z_notes: list[str] = []
    earnings_yield = (100.0 / pe) if (pe is not None and pe > 0) else None
    growth_ref = earn_g if earn_g is not None else rev_yoy

    # Stage classification: 獲利推動 vs 本益比修正
    if growth_ref is not None and growth_ref >= 15.0 and (pe is None or pe <= 38.0):
        z_raw += 1.0
        stage_tag = "獲利推動期"
        z_notes.append(f"屬「{stage_tag}」，成長動能跑贏 {us_10y:.2f}% 美債資金成本")
    elif earnings_yield is not None and earnings_yield >= us_10y + 1.0:
        z_raw += 0.8
        stage_tag = "高風險溢價定錨"
        z_notes.append(f"盈餘殖利率 {earnings_yield:.1f}% 明顯高於美債 {us_10y:.2f}%")
    elif pe is not None and pe >= 45.0 and us_10y >= 4.4:
        z_raw -= 1.0
        stage_tag = "高利率估值修正風險"
        z_notes.append(f"高利率 ({us_10y:.2f}%) 壓抑高本益比 ({pe:.1f}x)，防「本益比修正」")
    else:
        stage_tag = "中性估值觀望"
        z_notes.append(f"對照美債 {us_10y:.2f}% 估值尚屬均衡")

    if macro_delta >= 5.0:
        z_raw += 0.5
        z_notes.append("受惠當前總經／地緣主題順風")
    elif macro_delta <= -5.0:
        z_raw -= 0.7
        z_notes.append("處於總經逆風族群，留意減碼訊號")

    if dte is not None and dte > 180.0 and us_10y >= 4.4:
        z_raw -= 0.5
        z_notes.append("高槓桿受升息／高利率壓力較大")
    li_zhenyu_score = _clamp_star(z_raw)
    li_zhenyu_reason = "；".join(z_notes[:2])

    # =========================================================================
    # 4. 游庭皓: 景氣循環位階 (台灣燈號 / 美國 ISM PMI) 與資金水位調節
    # =========================================================================
    y_base = float(you_guidance.get("score", 3.0))
    y_raw = y_base
    y_notes: list[str] = []
    if market == "TW":
        cycle_label = f"台灣景氣{tw_cycle['light']}({tw_cycle['score']}分)"
    else:
        cycle_label = f"美國 ISM PMI {us_pmi['value']}"
    y_notes.append(f"{cycle_label}，建議總水位 {you_guidance['allocation']}")

    # High-cycle red-light environment favors low-volatility / yield / reasonable bias stocks
    if y_base <= 2.8:
        if (div_y is not None and div_y >= 3.5) or (atr_pct <= 2.2 and bias_20d <= 6.0):
            y_raw += 0.5
            y_notes.append("具防禦／低位階緩衝，高檔景氣較抗震")
        elif bias_20d >= 12.0 or atr_pct >= 4.5:
            y_raw -= 0.5
            y_notes.append("景氣高檔且股價乖離偏大，宜嚴控倉位")
    else:
        if close >= ma20 and (rev_yoy is None or rev_yoy > 0):
            y_raw += 0.3
            y_notes.append("景氣友善期順勢偏多配置")
    you_score = _clamp_star(y_raw)
    you_reason = "；".join(y_notes[:2])

    # =========================================================================
    # Weighted Confidence % (Swing vs Core)
    # =========================================================================
    swing_weighted = (
        sw_w["buffett"] * buffett_score
        + sw_w["livermore"] * livermore_score
        + sw_w["li_zhenyu"] * li_zhenyu_score
        + sw_w["you_tinghao"] * you_score
    )
    core_weighted = (
        co_w["buffett"] * buffett_score
        + co_w["livermore"] * livermore_score
        + co_w["li_zhenyu"] * li_zhenyu_score
        + co_w["you_tinghao"] * you_score
    )
    swing_conf_pct = round((swing_weighted / 5.0) * 100.0, 1)
    core_conf_pct = round((core_weighted / 5.0) * 100.0, 1)

    # =========================================================================
    # Deterministic Entry / Stop-Loss / Take-Profit Price Plans
    # =========================================================================
    # --- Swing Plan (Livermore-anchored) ---
    if close > 0:
        if near_pivot and bull_align and bias_20d <= 10.0:
            sw_entry_lo = round(close * 0.995, 2)
            sw_entry_hi = round(max(resistance, close * 1.02), 2)
            sw_strategy = "突破買進"
            sw_entry_text = f"{_fmt_price(sw_entry_lo, market)} ~ {_fmt_price(sw_entry_hi, market)}（{sw_strategy}關鍵點）"
            ref_entry = sw_entry_lo
        elif above_ma20:
            sw_entry_lo = round(max(support, ma20 * 0.99), 2)
            sw_entry_hi = round(min(close, ma20 * 1.03) if close > ma20 * 1.03 else close, 2)
            if sw_entry_lo > sw_entry_hi:
                sw_entry_lo, sw_entry_hi = round(close * 0.97, 2), round(close, 2)
            sw_strategy = "拉回承接"
            sw_entry_text = f"{_fmt_price(sw_entry_lo, market)} ~ {_fmt_price(sw_entry_hi, market)}（{sw_strategy} 20MA 支撐）"
            ref_entry = (sw_entry_lo + sw_entry_hi) / 2.0
        else:
            sw_entry_lo = round(ma20, 2)
            sw_entry_hi = round(ma20 * 1.02, 2)
            sw_strategy = "站回月線觀察"
            sw_entry_text = f"待重返 {_fmt_price(sw_entry_lo, market)} ~ {_fmt_price(sw_entry_hi, market)}（{sw_strategy}）"
            ref_entry = ma20

        # Strict Livermore stop-loss: bounded between -5% and -9% from ref_entry
        raw_stop = min(support * 0.985, ref_entry - 1.6 * atr14)
        min_allowed_stop = ref_entry * 0.91  # -9% cap (strictly within -7% ~ -10%)
        max_allowed_stop = ref_entry * 0.95  # at least -5% breathing room
        sw_stop = round(max(min_allowed_stop, min(max_allowed_stop, raw_stop)), 2)
        sw_stop_pct = ((sw_stop - ref_entry) / ref_entry) * 100.0
        sw_stop_text = f"{_fmt_price(sw_stop, market)}（{sw_stop_pct:.1f}%，跌破支撐／月線嚴格停損）"

        # Risk-reward >= 2.0x target + trailing stop rule
        risk = max(ref_entry - sw_stop, ref_entry * 0.05)
        sw_target = round(max(resistance * 1.04, ref_entry + 2.2 * risk), 2)
        sw_upside = ((sw_target - ref_entry) / ref_entry) * 100.0
        sw_target_text = f"{_fmt_price(sw_target, market)}（+{sw_upside:.1f}%；分批獲利＋跌破 10MA 移動停利）"

        # --- Core Plan (Buffett + Li Zhenyu margin-of-safety anchored) ---
        if pe is not None and pe >= 45.0:
            co_entry_lo = round(min(ma60 * 0.95, close * 0.88), 2)
            co_entry_hi = round(min(ma60, close * 0.94), 2)
            co_strategy = "高估值待安全邊際拉回"
        else:
            co_entry_lo = round(min(ma60, support * 0.98), 2)
            co_entry_hi = round(min(close, max(ma20, ma60 * 1.04)), 2)
            if co_entry_lo > co_entry_hi:
                co_entry_lo = round(co_entry_hi * 0.94, 2)
            co_strategy = "分批拉回承接"
        co_entry_text = f"{_fmt_price(co_entry_lo, market)} ~ {_fmt_price(co_entry_hi, market)}（{co_strategy}）"

        co_ref = (co_entry_lo + co_entry_hi) / 2.0
        co_stop = round(max(co_ref * 0.90, min(ma200 * 0.97, co_ref * 0.92)), 2)
        co_stop_pct = ((co_stop - co_ref) / co_ref) * 100.0
        co_stop_text = f"{_fmt_price(co_stop, market)}（{co_stop_pct:.1f}%，或單季營收／護城河結構轉壞）"

        co_target = round(max(resistance * 1.12, co_ref * 1.22), 2)
        co_upside = ((co_target - co_ref) / co_ref) * 100.0
        co_target_text = f"{_fmt_price(co_target, market)}（+{co_upside:.1f}%；估值嚴重高估或總經轉逆風時分批停利）"
    else:
        sw_entry_text = sw_stop_text = sw_target_text = "N/A"
        co_entry_text = co_stop_text = co_target_text = "N/A"

    # =========================================================================
    # Consensus / Conflict One-Liner (deterministic baseline, later enriched by Gemini)
    # =========================================================================
    named_scores = [
        ("巴菲特(基本面)", buffett_score),
        ("李佛摩(技術動能)", livermore_score),
        ("李鎮宇(利率估值)", li_zhenyu_score),
        ("游庭皓(景氣水位)", you_score),
    ]
    best_m, best_v = max(named_scores, key=lambda x: x[1])
    worst_m, worst_v = min(named_scores, key=lambda x: x[1])

    if best_v - worst_v >= 2.0:
        one_liner = (
            f"專家觀點分歧：{best_m}最看好({best_v:.1f}分)，但{worst_m}僅給{worst_v:.1f}分，"
            f"建議順應{stage_tag}並嚴守 {you_guidance['allocation']} 水位紀律。"
        )
    elif min(s for _, s in named_scores) >= 3.5:
        one_liner = (
            f"四專家高度共識：{best_m}領銜({best_v:.1f}分)且無明顯短板，"
            f"屬「{stage_tag}」優質標的，可依計畫分批操作。"
        )
    else:
        one_liner = (
            f"{best_m}表現較佳({best_v:.1f}分)，主要受限於{worst_m}({worst_v:.1f}分)，"
            f"在{cycle_label}下宜控制單檔倉位並嚴守停損。"
        )

    return {
        "scores": {
            "buffett": buffett_score,
            "livermore": livermore_score,
            "li_zhenyu": li_zhenyu_score,
            "you_tinghao": you_score,
        },
        "swing_confidence_pct": swing_conf_pct,
        "core_confidence_pct": core_conf_pct,
        "stage_tag": stage_tag,
        "allocation_hint": you_guidance["allocation"],
        "details": {
            "buffett": buffett_reason,
            "livermore": livermore_reason,
            "li_zhenyu": li_zhenyu_reason,
            "you_tinghao": you_reason,
        },
        "swing_plan": {
            "entry": sw_entry_text,
            "stop_loss": sw_stop_text,
            "take_profit": sw_target_text,
        },
        "core_plan": {
            "entry": co_entry_text,
            "stop_loss": co_stop_text,
            "take_profit": co_target_text,
        },
        "one_liner": one_liner,
    }
