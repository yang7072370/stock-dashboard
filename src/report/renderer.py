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


def build_macro_card_links(report_data: dict[str, Any]) -> dict[str, Any]:
    """Build clickable source references for Executive Overview, Macro Regime, and Upcoming Events cards."""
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
