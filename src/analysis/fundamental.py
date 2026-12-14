"""Fundamental quality, growth, and valuation scoring for TW and US equities."""

from __future__ import annotations

from typing import Any


def _clamp(val: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return float(max(lo, min(hi, val)))


def compute_fundamental_metrics(
    market: str, fund: dict[str, Any] | None, rate_direction: str = "neutral"
) -> dict[str, Any]:
    """Compute fundamental score (0-100) and key highlights for TW or US stock."""
    if not fund:
        return {
            "has_data": False,
            "fundamental_score": 45.0,
            "positive_eps": True,
            "signals": ["尚無完整財報快照"],
            "summary": {},
        }

    hawkish = str(rate_direction).lower() in ("hawkish", "tightening", "rising")
    score = 45.0
    signals: list[str] = []

    if market == "TW":
        pe = fund.get("pe")
        pb = fund.get("pb")
        div_y = fund.get("dividend_yield")
        rev_yoy = fund.get("rev_yoy")
        rev_mom = fund.get("rev_mom")
        cum_yoy = fund.get("cum_rev_yoy")
        eps_q = fund.get("eps_quarterly")
        op_margin = fund.get("operating_margin")

        # 1. Revenue growth (Taiwan's most timely fundamental alpha)
        if rev_yoy is not None:
            if rev_yoy >= 30.0:
                score += 18.0
                signals.append(f"月營收高成長 (YoY +{rev_yoy:.1f}%)")
            elif rev_yoy >= 12.0:
                score += 12.0
                signals.append(f"月營收穩健成長 (YoY +{rev_yoy:.1f}%)")
            elif rev_yoy > 0:
                score += 5.0
            elif rev_yoy <= -20.0:
                score -= 14.0
                signals.append(f"月營收顯著衰退 (YoY {rev_yoy:.1f}%)")
            elif rev_yoy < -5.0:
                score -= 7.0

        if rev_mom is not None and rev_yoy is not None and rev_mom > 0 and rev_yoy > 5.0:
            score += 5.0
            signals.append("月營收年月雙增")

        if cum_yoy is not None:
            if cum_yoy >= 20.0:
                score += 8.0
            elif cum_yoy > 0:
                score += 4.0
            elif cum_yoy < -15.0:
                score -= 8.0

        # 2. Profitability & EPS
        positive_eps = True
        if eps_q is not None:
            if eps_q > 2.0:
                score += 10.0
                signals.append(f"單季 EPS 強勁 ({eps_q:.2f} 元)")
            elif eps_q > 0.5:
                score += 6.0
            elif eps_q > 0:
                score += 2.0
            else:
                positive_eps = False
                score -= 16.0
                signals.append(f"單季虧損 (EPS {eps_q:.2f})")

        if op_margin is not None:
            if op_margin >= 20.0:
                score += 9.0
                signals.append(f"高營業利益率 ({op_margin:.1f}%)")
            elif op_margin >= 10.0:
                score += 5.0
            elif op_margin < 0:
                score -= 8.0

        # 3. Valuation & Yield
        if pe is not None and pe > 0:
            if 8.0 <= pe <= 22.0:
                score += 10.0
                signals.append(f"本益比合理 ({pe:.1f}x)")
            elif 22.0 < pe <= 35.0:
                score += 4.0
            elif pe > 60.0:
                score -= 10.0 if hawkish else 6.0
                signals.append(f"本益比偏高 ({pe:.1f}x)")
        elif pe is None:
            # Missing PE on TWSE often means trailing negative earnings
            if eps_q is not None and eps_q <= 0:
                positive_eps = False

        if div_y is not None:
            if div_y >= 4.0:
                score += 7.0
                signals.append(f"殖利率保護 ({div_y:.1f}%)")
            elif div_y >= 2.0:
                score += 3.0

        return {
            "has_data": True,
            "fundamental_score": round(_clamp(score), 1),
            "positive_eps": positive_eps,
            "signals": signals[:4],
            "summary": {
                "pe": pe,
                "pb": pb,
                "dividend_yield": div_y,
                "rev_yoy": rev_yoy,
                "rev_mom": rev_mom,
                "cum_rev_yoy": cum_yoy,
                "eps_quarterly": eps_q,
                "operating_margin": op_margin,
            },
        }

    # --- US Market Fundamental Scoring ---
    pe = fund.get("pe")
    fpe = fund.get("forward_pe")
    peg = fund.get("peg")
    roe = fund.get("roe")
    op_m = fund.get("operating_margin")
    gross_m = fund.get("gross_margin")
    rev_yoy = fund.get("rev_yoy")
    earn_g = fund.get("earnings_growth")
    dte = fund.get("debt_to_equity")
    fcf_y = fund.get("fcf_yield")
    eps = fund.get("eps")
    feps = fund.get("forward_eps")

    positive_eps = True
    if (eps is not None and eps <= 0) and (feps is None or feps <= 0):
        positive_eps = False
        score -= 14.0
        signals.append("尚未轉盈 (EPS 為負)")

    # 1. Growth
    if rev_yoy is not None:
        if rev_yoy >= 20.0:
            score += 14.0
            signals.append(f"營收高成長 (+{rev_yoy:.1f}%)")
        elif rev_yoy >= 8.0:
            score += 9.0
            signals.append(f"營收穩健成長 (+{rev_yoy:.1f}%)")
        elif rev_yoy > 0:
            score += 3.0
        elif rev_yoy < -8.0:
            score -= 10.0

    if earn_g is not None:
        if earn_g >= 20.0:
            score += 10.0
            signals.append(f"盈餘加速成長 (+{earn_g:.1f}%)")
        elif earn_g > 5.0:
            score += 5.0
        elif earn_g < -15.0:
            score -= 8.0

    # 2. Quality & Cash Flow (extra emphasis in hawkish/high-rate environments)
    if roe is not None:
        if roe >= 20.0:
            score += 12.0
            signals.append(f"高 ROE ({roe:.1f}%)")
        elif roe >= 12.0:
            score += 7.0
        elif roe < 0:
            score -= 8.0

    if op_m is not None:
        if op_m >= 25.0:
            score += 10.0
            signals.append(f"高營業利益率 ({op_m:.1f}%)")
        elif op_m >= 12.0:
            score += 5.0
        elif op_m < 0:
            score -= 8.0

    if fcf_y is not None:
        if fcf_y >= 4.0:
            score += 10.0 if hawkish else 7.0
            signals.append(f"自由現金流充沛 (FCF Yield {fcf_y:.1f}%)")
        elif fcf_y > 1.5:
            score += 4.0
        elif fcf_y < 0:
            score -= 10.0 if hawkish else 6.0
            signals.append("自由現金流為負")

    if dte is not None:
        if dte < 60.0:
            score += 5.0 if hawkish else 3.0
        elif dte > 200.0:
            score -= 8.0 if hawkish else 4.0
            signals.append(f"負債比偏高 (D/E {dte:.0f}%)")

    # 3. Valuation
    val_pe = fpe if (fpe is not None and fpe > 0) else pe
    if val_pe is not None and val_pe > 0:
        if 10.0 <= val_pe <= 26.0:
            score += 9.0
            signals.append(f"預估本益比合理 ({val_pe:.1f}x)")
        elif 26.0 < val_pe <= 38.0:
            score += 3.0
        elif val_pe > 65.0:
            score -= 10.0 if hawkish else 6.0
            signals.append(f"高估值溢價 ({val_pe:.1f}x)")

    if peg is not None and 0 < peg <= 1.6:
        score += 7.0
        signals.append(f"PEG 具成長性價比 ({peg:.2f})")

    return {
        "has_data": True,
        "fundamental_score": round(_clamp(score), 1),
        "positive_eps": positive_eps,
        "signals": signals[:4],
        "summary": {
            "pe": pe,
            "forward_pe": fpe,
            "peg": peg,
            "roe": roe,
            "gross_margin": gross_m,
            "operating_margin": op_m,
            "rev_yoy": rev_yoy,
            "earnings_growth": earn_g,
            "fcf_yield": fcf_y,
            "debt_to_equity": dte,
        },
    }
