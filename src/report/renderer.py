"""Render selection_data.json into dashboard.html, report.md, and email_body.html."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .site_builder import build_static_site


TEMPLATE_DIR = Path(__file__).parent / "templates"


def build_external_links(stock: dict[str, Any]) -> dict[str, str]:
    """Build verified third-party quote & technical chart URLs for TW and US stocks."""
    ticker = str(stock.get("ticker") or stock.get("code") or "").strip()
    code = str(stock.get("code") or ticker.split(".")[0]).strip()
    market = str(stock.get("market") or "US").upper()

    if market == "TW":
        exchange = str(stock.get("exchange") or "").upper()
        is_otc = exchange == "TPEX" or ticker.upper().endswith(".TWO")
        tv_ex = "TPEX" if is_otc else "TWSE"
        yh_ticker = ticker if "." in ticker else f"{code}.{'TWO' if is_otc else 'TW'}"
        return {
            "primary": f"https://tw.tradingview.com/symbols/{tv_ex}-{quote(code)}/",
            "primary_label": "TradingView",
            "chart": f"https://tw.tradingview.com/chart/?symbol={tv_ex}:{quote(code)}",
            "secondary": f"https://tw.stock.yahoo.com/quote/{quote(yh_ticker)}/technical-analysis",
            "secondary_label": "Yahoo 奇摩技術分析",
            "news": f"https://tw.stock.yahoo.com/quote/{quote(yh_ticker)}/news",
            "chips_ref": f"https://tw.stock.yahoo.com/quote/{quote(yh_ticker)}/institutional-trading",
            "fundamentals_ref": f"https://tw.stock.yahoo.com/quote/{quote(yh_ticker)}/revenue",
        }

    tv_sym = code.replace("-", ".")
    return {
        "primary": f"https://tw.tradingview.com/symbols/{quote(tv_sym)}/",
        "primary_label": "TradingView",
        "chart": f"https://tw.tradingview.com/chart/?symbol={quote(tv_sym)}",
        "secondary": f"https://finance.yahoo.com/quote/{quote(ticker)}/",
        "secondary_label": "Yahoo Finance 24H報價",
        "news": f"https://finance.yahoo.com/quote/{quote(ticker)}/news/",
        "chips_ref": f"https://finance.yahoo.com/quote/{quote(ticker)}/holders/",
        "fundamentals_ref": f"https://finance.yahoo.com/quote/{quote(ticker)}/financials/",
    }


def build_stock_references(
    stock: dict[str, Any], news_references: list[dict[str, str]] | None = None
) -> list[dict[str, str]]:
    """Build company-specific catalyst, outlook & material announcement links (no generic Yahoo metric tabs)."""
    existing = stock.get("reference_links") or []
    # Preserve real per-stock news/announcement references already fetched by stock_news.py
    refs: list[dict[str, str]] = [
        r for r in existing
        if r.get("url") and r.get("category") not in ("籌碼依據", "財報營收", "機構籌碼", "財報品質", "個股新聞")
    ]
    seen_urls = {r["url"] for r in refs}

    market = str(stock.get("market") or "US").upper()
    code = str(stock.get("code") or "").strip()
    name = str(stock.get("name") or "").strip()

    # Supplement with any direct-company news hits from today's macro RSS pool
    if news_references and len(refs) < 4:
        clean_name = name.replace("-KY", "").replace("*", "").strip()
        tokens = [tok for tok in (code, clean_name.split()[0] if clean_name else "") if len(tok) >= 3 or (market == "TW" and tok.isdigit())]
        for art in news_references:
            u = art.get("url", "")
            t = art.get("title", "")
            if not u or not t or u in seen_urls:
                continue
            tl = t.lower()
            if any(tok.lower() in tl for tok in tokens):
                seen_urls.add(u)
                refs.insert(
                    0,
                    {
                        "category": "📰 焦點新聞",
                        "label": f"{art.get('source', 'News')}｜{t[:70]}" + ("…" if len(t) > 70 else ""),
                        "url": u,
                        "source": art.get("source", "News"),
                    },
                )
                if len(refs) >= 4:
                    break

    # Ensure at least one official announcement / disclosure lookup link exists
    if not any("重訊" in str(r.get("category", "")) for r in refs):
        if market == "TW":
            clean_name = name.replace("-KY", "").replace("*", "").strip()
            refs.append(
                {
                    "category": "🏛️ 官方重訊",
                    "label": f"公開資訊觀測站 (MOPS)／{code} {clean_name} 重大訊息查詢",
                    "url": f"https://news.google.com/search?q={quote_plus(f'{code} {clean_name} 重訊 OR 重大訊息 OR 法說')}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
                    "source": "重訊專查",
                }
            )
        else:
            refs.append(
                {
                    "category": "🏛️ SEC重訊",
                    "label": f"SEC EDGAR 官方申報 ({code} 8-K 重大訊息 / 10-Q 財報)",
                    "url": f"https://www.sec.gov/edgar/search/#/q={quote_plus(code)}&forms=8-K,10-Q,10-K",
                    "source": "SEC EDGAR",
                }
            )
    return refs[:4]


THEME_NEWS_KEYWORDS: dict[str, tuple[str, ...]] = {
    "semiconductors_ai_leaders": ("tsmc", "nvidia", "nvda", "amd", "broadcom", "semiconductor", "chip", "wafer", "ai ", "台積電", "半導體", "晶片", "輝達"),
    "memory_hbm": ("memory", "hbm", "dram", "nand", "micron", "sk hynix", "記憶體", "美光"),
    "ai_software_cloud": ("software", "cloud", "openai", "anthropic", "microsoft", "google", "oracle", "saas", "agent", "軟體", "雲端"),
    "cybersecurity": ("cyber", "cve", "hack", "ransomware", "vulnerability", "cisa", "security", "breach", "malware", "資安", "漏洞", "駭客"),
    "defense_aerospace": ("defense", "military", "war", "missile", "nato", "taiwan strait", "arms", "pentagon", "軍工", "國防", "軍售", "戰事", "台海"),
    "energy_oil_shipping": ("oil", "crude", "energy", "opec", "hormuz", "shipping", "tanker", "lng", "gas", "油價", "能源", "航運", "海峽"),
    "edge_ai_robotics": ("robot", "robotics", "edge ai", "automation", "humanoid", "industrial", "機器人", "邊緣", "自動化"),
    "low_earth_orbit_satellite": ("satellite", "starlink", "space", "orbit", "spacex", "衛星", "太空"),
    "financials_rate_beneficiary": ("bank", "fed", "rate", "yield", "treasury", "jpmorgan", "financial", "央行", "升息", "金融", "利率"),
    "pcb_optical_high_beta": ("pcb", "optical", "photonics", "cpo", "fiber", "光通訊", "載板"),
    "high_leverage_ai_infra": ("data center", "capex", "power", "nuclear", "utility", "server", "cooling", "financing", "debt", "資料中心", "資本支出", "伺服器", "重電", "電力"),
    "rate_sensitive_domestic": ("housing", "homebuilder", "real estate", "mortgage", "property", "retail", "房市", "營建", "房貸", "內需", "信用管制"),
    "healthcare_defensive": ("pharma", "biotech", "fda", "drug", "healthcare", "medical", "生技", "醫療", "製藥"),
    "ev_autonomous_mobility": ("tesla", "ev ", "electric vehicle", "autonomous", "robotaxi", "auto", "電動車", "自駕", "特斯拉"),
}


def _match_theme_sources(
    th: dict[str, Any], news_refs: list[dict[str, str]]
) -> list[dict[str, str]]:
    """Pair a briefing theme adjustment with up to 3 best-matching real news links."""
    theme_key = str(th.get("theme") or "").strip()
    label = str(th.get("label") or theme_key).strip()
    reason = str(th.get("reason") or "").strip()

    kws = list(THEME_NEWS_KEYWORDS.get(theme_key, ()))
    # Also harvest distinctive tokens from label/reason (English words >= 3 chars or 2+ char Chinese terms)
    extra_tokens: list[str] = []
    for raw in (label, reason):
        for tok in raw.replace("、", " ").replace("／", " ").replace("/", " ").replace("，", " ").replace("（", " ").replace("）", " ").split():
            tok_clean = tok.strip(".,:;!?()[]\"'")
            if len(tok_clean) >= 3 and tok_clean.isascii():
                extra_tokens.append(tok_clean.lower())

    scored: list[tuple[int, dict[str, str]]] = []
    seen_urls: set[str] = set()
    for art in news_refs:
        u = art.get("url", "")
        t = art.get("title", "")
        if not u or not t or u in seen_urls:
            continue
        tl = f" {t.lower()} "
        pts = sum(2 for k in kws if k in tl)
        pts += sum(3 for tok in extra_tokens if tok in tl)
        if pts > 0:
            seen_urls.add(u)
            scored.append(
                (
                    pts,
                    {
                        "source": art.get("source", "新聞來源"),
                        "title": t,
                        "url": u,
                    },
                )
            )

    scored.sort(key=lambda x: x[0], reverse=True)
    matched = [item for _, item in scored[:3]]

    if not matched:
        q_text = f"{label} {reason[:24]}".strip() or theme_key
        is_zh = any("\u4e00" <= ch <= "\u9fff" for ch in q_text)
        if is_zh:
            fb_url = f"https://news.google.com/search?q={quote_plus(q_text)}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
        else:
            fb_url = f"https://news.google.com/search?q={quote_plus(q_text)}&hl=en-US&gl=US&ceid=US:en"
        matched.append(
            {
                "source": "追蹤新聞",
                "title": f"搜尋「{label}」最新相關新聞報導",
                "url": fb_url,
            }
        )
    return matched


def build_macro_card_links(report_data: dict[str, Any]) -> dict[str, Any]:
    """Build clickable source references for Executive Overview, Macro Regime, Themes, and Upcoming Events cards."""
    macro = report_data.get("macro") or {}
    news_refs: list[dict[str, str]] = [
        n for n in (macro.get("news_references") or []) if n.get("url") and n.get("title")
    ]

    # Pick balanced top sources across the 3 pillars for Executive Overview
    by_pillar: dict[str, list[dict[str, str]]] = {}
    for art in news_refs:
        p = art.get("pillar") or "其他"
        by_pillar.setdefault(p, []).append(art)

    executive_refs: list[dict[str, str]] = []
    seen_exec: set[str] = set()
    for p_key in ("【國際地緣與美股】", "【台灣政經與台股】", "【前瞻科技與資安】"):
        for art in (by_pillar.get(p_key) or [])[:2]:
            if art["url"] not in seen_exec:
                seen_exec.add(art["url"])
                executive_refs.append(art)
                if len(executive_refs) >= 5:
                    break
    if not executive_refs:
        executive_refs = news_refs[:4]

    # Pick macro/geopolitical/central-bank focused articles for Macro Regime card
    macro_kws = ("fed", "rate", "inflation", "cpi", "ppi", "oil", "war", "tariff", "treasury", "central bank", "央行", "升息", "地緣", "美股", "台股", "外資", "關稅")
    regime_refs: list[dict[str, str]] = []
    seen_reg: set[str] = set()
    for art in news_refs:
        tl = art["title"].lower()
        if any(k in tl for k in macro_kws) and art["url"] not in seen_reg:
            seen_reg.add(art["url"])
            regime_refs.append(art)
            if len(regime_refs) >= 4:
                break
    for art in news_refs:
        if len(regime_refs) >= 4:
            break
        if art["url"] not in seen_reg:
            seen_reg.add(art["url"])
            regime_refs.append(art)

    # Pair each theme adjustment with its detail reason + matched source links + TW/US stock picks
    theme_recs_map = report_data.get("theme_recommendations") or {}
    if not theme_recs_map and (macro.get("theme_adjustments") or []):
        # Fallback: compute from stocks already present in report_data (e.g. standalone re-renders/tests)
        from src.analysis.macro_schema import build_theme_stock_recommendations, load_sector_mapping

        cfg_path = Path(__file__).resolve().parent.parent.parent / "config" / "sector_mapping.yaml"
        s_map = load_sector_mapping(cfg_path)
        tw_pool: list[dict[str, Any]] = []
        us_pool: list[dict[str, Any]] = []
        sel_set: set[str] = set()
        for bucket in ("watchlist", "tw_swing", "tw_core", "us_swing", "us_core"):
            for st in report_data.get(bucket) or []:
                if not isinstance(st, dict) or not st.get("ticker"):
                    continue
                sel_set.add(st["ticker"])
                if str(st.get("market", "")).upper() == "TW":
                    tw_pool.append(st)
                else:
                    us_pool.append(st)
        theme_recs_map = build_theme_stock_recommendations(
            macro_ctx=macro,
            sector_mapping=s_map,
            tw_evaluated=tw_pool,
            us_evaluated=us_pool,
            selected_tickers=sel_set,
            top_k_per_market=3,
        )

    def _enrich_picks(picks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for p in picks or []:
            links = build_external_links(p)
            tech = p.get("technical") or {
                "close": p.get("close"),
                "change_1d_pct": p.get("change_1d_pct"),
            }
            out.append({**p, "technical": tech, "url": links["primary"], "chart_url": links["chart"]})
        return out

    theme_items: list[dict[str, Any]] = []
    for th in macro.get("theme_adjustments") or []:
        if not isinstance(th, dict):
            continue
        th_key = str(th.get("theme") or "")
        delta = th.get("score_delta", 0)
        rec_info = theme_recs_map.get(th_key) or {}
        theme_items.append(
            {
                "theme": th_key,
                "label": str(th.get("label") or th_key),
                "direction": str(th.get("direction") or ("tailwind" if delta > 0 else "headwind")),
                "score_delta": delta,
                "reason": str(th.get("reason") or ""),
                "sources": _match_theme_sources(th, news_refs),
                "tw_picks": _enrich_picks(rec_info.get("tw") or []),
                "us_picks": _enrich_picks(rec_info.get("us") or []),
                "pick_note": str(rec_info.get("stance_note") or ""),
            }
        )

    # Pair each upcoming event with its best matching real news URL or targeted Google News lookup URL
    event_items: list[dict[str, str]] = []
    event_kw_hints = {
        "ppi": ("ppi", "producer price", "inflation"),
        "cpi": ("cpi", "consumer price", "inflation"),
        "fed": ("fed", "fomc", "powell", "rate"),
        "聯準會": ("fed", "fomc", "powell", "rate"),
        "央行": ("央行", "central bank", "ecb", "boj", "boe", "rate"),
        "財報": ("earnings", "results", "quarter", "財報"),
        "g20": ("g20", "trump", "xi", "summit"),
        "美光": ("micron", "mu ", "memory"),
        "甲骨文": ("oracle", "orcl"),
        "四巫日": ("quadruple witching", "options", "wall street"),
    }
    for raw_ev in macro.get("upcoming_events") or []:
        if isinstance(raw_ev, dict):
            ev_text = str(raw_ev.get("text") or raw_ev.get("title") or "").strip()
            ev_url = str(raw_ev.get("url") or "").strip()
            ev_src = str(raw_ev.get("source") or "來源").strip()
        else:
            ev_text = str(raw_ev).strip()
            ev_url = ""
            ev_src = ""
        if not ev_text:
            continue

        if not ev_url:
            ev_low = ev_text.lower()
            matched_art = None
            for trigger, kws in event_kw_hints.items():
                if trigger in ev_low:
                    matched_art = next(
                        (a for a in news_refs if any(k in a["title"].lower() for k in kws)),
                        None,
                    )
                    if matched_art:
                        break
            if matched_art:
                ev_url = matched_art["url"]
                ev_src = matched_art.get("source", "新聞來源")
            else:
                # Targeted live event verification link
                clean_q = ev_text.split("（")[0].split("(")[0].strip()[:48]
                is_zh = any("\u4e00" <= ch <= "\u9fff" for ch in clean_q)
                if is_zh:
                    ev_url = f"https://news.google.com/search?q={quote_plus(clean_q)}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
                else:
                    ev_url = f"https://news.google.com/search?q={quote_plus(clean_q)}&hl=en-US&gl=US&ceid=US:en"
                ev_src = "追蹤新聞"

        event_items.append({"text": ev_text, "url": ev_url, "source": ev_src or "來源"})

    return {
        "executive_refs": executive_refs[:4],
        "regime_refs": regime_refs[:4],
        "theme_items": theme_items,
        "event_items": event_items,
    }


def apply_commentary(
    report_data: dict[str, Any], commentary_path: Path | None
) -> dict[str, Any]:
    """Overlay Agent-generated Chinese qualitative commentary onto report_data."""
    if not commentary_path or not commentary_path.exists():
        return report_data
    raw = json.loads(commentary_path.read_text(encoding="utf-8"))
    if raw.get("executive_overview"):
        report_data["executive_overview"] = raw["executive_overview"]

    stock_notes: dict[str, str] = raw.get("stock_commentaries", {}) or {}
    master_notes: dict[str, str] = raw.get("masters_one_liners", {}) or {}
    for bucket in ("watchlist", "tw_swing", "tw_core", "us_swing", "us_core"):
        for item in report_data.get(bucket, []) or []:
            t = item["ticker"]
            code = item.get("code", "")
            note = stock_notes.get(t) or stock_notes.get(code)
            if note:
                item["ai_commentary"] = note
            m_note = master_notes.get(t) or master_notes.get(code)
            if m_note and isinstance(item.get("four_masters"), dict):
                item["four_masters"]["one_liner"] = m_note
    return report_data


def render_all_reports(
    report_data: dict[str, Any],
    output_dir: Path,
    commentary_path: Path | None = None,
) -> dict[str, Path]:
    """Write selection_data.json, dashboard.html, report.md, and email_body.html."""
    output_dir.mkdir(parents=True, exist_ok=True)
    data = apply_commentary(report_data, commentary_path)

    # Enrich all stock entries with verified external chart/quote links & company news/announcement references
    news_refs = (data.get("macro") or {}).get("news_references") or []
    for bucket in ("watchlist", "tw_swing", "tw_core", "us_swing", "us_core"):
        for item in data.get(bucket, []) or []:
            item["external_links"] = build_external_links(item)
            item["reference_links"] = build_stock_references(item, news_refs)

    # Enrich top cards (Executive Overview, Macro Regime, Upcoming Events) with clickable source links
    data["macro_card_links"] = build_macro_card_links(data)

    # Persist updated JSON
    json_path = output_dir / "selection_data.json"
    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    env = Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )

    dashboard_path = output_dir / "dashboard.html"
    md_path = output_dir / "report.md"
    email_path = output_dir / "email_body.html"

    dashboard_html = env.get_template("dashboard.html.j2").render(
        data=data,
        data_json=json.dumps(data, ensure_ascii=False),
    )
    dashboard_path.write_text(dashboard_html, encoding="utf-8")

    md_text = env.get_template("report.md.j2").render(data=data)
    md_path.write_text(md_text, encoding="utf-8")

    email_html = env.get_template("email_report.html.j2").render(data=data)
    email_path.write_text(email_html, encoding="utf-8")

    # Sync deploy-ready static site (`site/`) whenever output_dir is under a dated reports folder
    site_outputs: dict[str, Path] = {}
    if output_dir.parent.name == "reports":
        site_res = build_static_site(output_dir.parent, output_dir.parent.parent / "site")
        site_outputs["site_index"] = site_res["index"]

    return {
        "json": json_path,
        "dashboard": dashboard_path,
        "markdown": md_path,
        "email_html": email_path,
        **site_outputs,
    }
