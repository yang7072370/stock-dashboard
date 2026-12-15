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
        }

    tv_sym = code.replace("-", ".")
    return {
        "primary": f"https://tw.tradingview.com/symbols/{quote(tv_sym)}/",
        "primary_label": "TradingView",
        "chart": f"https://tw.tradingview.com/chart/?symbol={quote(tv_sym)}",
        "secondary": f"https://finance.yahoo.com/quote/{quote(ticker)}/",
        "secondary_label": "Yahoo Finance 24H報價",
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

    # Enrich all stock entries with verified external chart/quote links
    for bucket in ("watchlist", "tw_swing", "tw_core", "us_swing", "us_core"):
        for item in data.get(bucket, []) or []:
            item["external_links"] = build_external_links(item)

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
