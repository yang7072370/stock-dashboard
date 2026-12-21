"""Render selection_data.json into dashboard.html, report.md, and email_body.html."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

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
    """Build curated external reference links (verifiable data sources + matched RSS news articles)."""
    links = stock.get("external_links") or build_external_links(stock)
    market = str(stock.get("market") or "US").upper()
    code = str(stock.get("code") or "").strip()
    name = str(stock.get("name") or "").strip()
    sector = str(stock.get("sector") or "").strip()
    sub = str(stock.get("sub_industry") or "").strip()
    themes = (stock.get("macro") or {}).get("themes_swing") or []

    refs: list[dict[str, str]] = []
    if market == "TW":
        refs.append({"category": "籌碼依據", "label": f"Yahoo 奇摩｜{code} 三大法人買賣超", "url": links["chips_ref"], "source": "Yahoo股市"})
        refs.append({"category": "財報營收", "label": f"Yahoo 奇摩｜{code} 月營收與獲利", "url": links["fundamentals_ref"], "source": "Yahoo股市"})
        refs.append({"category": "個股新聞", "label": f"Yahoo 奇摩｜{code} {name} 即時新聞", "url": links["news"], "source": "Yahoo股市"})
    else:
        refs.append({"category": "機構籌碼", "label": f"Yahoo Finance｜{code} 機構持股與內部人", "url": links["chips_ref"], "source": "Yahoo Finance"})
        refs.append({"category": "財報品質", "label": f"Yahoo Finance｜{code} 損益表與自由現金流", "url": links["fundamentals_ref"], "source": "Yahoo Finance"})
        refs.append({"category": "個股新聞", "label": f"Yahoo Finance｜{code} 最新外媒新聞", "url": links["news"], "source": "Yahoo Finance"})

    # Match up to 2 real RSS news articles directly tied to this stock or its active macro theme
    if news_references:
        name_tokens = [tok for tok in (code, name.split()[0] if name else "") if len(tok) >= 2]
        theme_keywords: list[str] = []
        theme_str = " ".join(themes) + " " + sector + " " + sub
        kw_map = {
            "資安": ["cyber", "cve", "security", "hack", "資安", "漏洞"],
            "軍工": ["defense", "aerospace", "military", "nato", "軍工", "軍售", "國防"],
            "航太": ["defense", "aerospace", "boeing", "lockheed", "航太"],
            "半導體": ["semiconductor", "chip", "tsmc", "nvidia", "ai ", "半導體", "台積電", "晶片"],
            "記憶體": ["memory", "micron", "hbm", "dram", "記憶體"],
            "能源": ["oil", "energy", "opec", "hormuz", "shipping", "能源", "油價", "航運"],
            "航運": ["shipping", "airline", "freight", "航運", "航空"],
            "軟體": ["ai ", "cloud", "software", "anthropic", "openai", "軟體", "雲端"],
            "金融": ["fed", "rate", "bank", "treasury", "央行", "升息", "金融"],
            "衛星": ["satellite", "space", "starlink", "衛星"],
            "機器人": ["robot", "edge ai", "automation", "機器人"],
        }
        for k, kws in kw_map.items():
            if k in theme_str:
                theme_keywords.extend(kws)

        direct_hits: list[dict[str, str]] = []
        theme_hits: list[dict[str, str]] = []
        seen_urls: set[str] = set()
        for art in news_references:
            u = art.get("url", "")
            t = art.get("title", "")
            if not u or not t or u in seen_urls:
                continue
            tl = t.lower()
            if any(tok.lower() in tl for tok in name_tokens if len(tok) >= 3 or (market == "TW" and tok.isdigit())):
                seen_urls.add(u)
                direct_hits.append(art)
            elif theme_keywords and any(kw in tl for kw in theme_keywords):
                seen_urls.add(u)
                theme_hits.append(art)

        for art in (direct_hits + theme_hits)[:2]:
            refs.append(
                {
                    "category": "相關新聞" if art in direct_hits else "主題新聞",
                    "label": art["title"][:78] + ("…" if len(art["title"]) > 78 else ""),
                    "url": art["url"],
                    "source": art.get("source", "News"),
                }
            )
    return refs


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

    # Enrich all stock entries with verified external chart/quote links & selection references
    news_refs = (data.get("macro") or {}).get("news_references") or []
    for bucket in ("watchlist", "tw_swing", "tw_core", "us_swing", "us_core"):
        for item in data.get(bucket, []) or []:
            item["external_links"] = build_external_links(item)
            item["reference_links"] = build_stock_references(item, news_refs)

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
