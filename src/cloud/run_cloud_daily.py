"""End-to-end cloud runner for GitHub Actions (zero local PC required)."""

from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
import yaml

from src.analysis.macro_schema import load_sector_mapping
from src.cloud.expert_feeds import (
    build_expert_briefing_for_gemini,
    fetch_daily_expert_observations,
)
from src.cloud.gas_bridge import (
    fetch_briefings_via_gas,
    fetch_watchlist_csv_via_gas,
    send_email_via_gas,
)
from src.cloud.gemini_analyst import (
    extract_macro_context_with_gemini,
    generate_commentary_with_gemini,
    research_daily_briefings_with_search,
)
from src.cloud.gmail_imap_smtp import fetch_recent_briefings_imap, send_html_email_smtp
from src.cloud.news_rss import fetch_rss_briefings
from src.report.renderer import render_all_reports
from src.report.site_builder import build_static_site
from src.run_screener import ROOT_DIR, run_pipeline

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("cloud.runner")


def _taipei_today() -> str:
    tz = timezone(timedelta(hours=8))
    return datetime.now(tz).strftime("%Y-%m-%d")


def _download_watchlist_csv_url(url: str, dest: Path) -> bool:
    if not url:
        return False
    try:
        resp = requests.get(url.strip(), timeout=20)
        resp.raise_for_status()
        text = resp.text.strip()
        if "ticker" in text.lower() or "market" in text.lower():
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
            logger.info("Synced remote watchlist CSV from URL (%d bytes)", len(text))
            return True
    except Exception as exc:
        logger.warning("Failed to fetch WATCHLIST_CSV_URL: %s", exc)
    return False


def _restore_historical_site_dates(existing_site_dir: Path, reports_root: Path) -> int:
    """Copy historical YYYY-MM-DD/index.html from gh-pages into reports/ so dates.json keeps full history."""
    if not existing_site_dir.exists():
        return 0
    restored = 0
    for child in existing_site_dir.iterdir():
        if child.is_dir() and len(child.name) == 10 and (child / "index.html").exists():
            target_dir = reports_root / child.name
            target_html = target_dir / "dashboard.html"
            if not target_html.exists():
                target_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(child / "index.html", target_html)
                restored += 1
    if restored:
        logger.info("Preserved %d historical dashboard dates from existing gh-pages", restored)
    return restored


def main() -> None:
    run_date = os.environ.get("RUN_DATE") or _taipei_today()
    gas_url = os.environ.get("GAS_BRIDGE_URL", "").strip()
    gas_secret = os.environ.get("GAS_BRIDGE_SECRET", "").strip()
    gmail_addr = os.environ.get("GMAIL_ADDRESS", "").strip()
    gmail_pwd = os.environ.get("GMAIL_APP_PASSWORD", "").strip()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    watchlist_csv_url = os.environ.get("WATCHLIST_CSV_URL", "").strip()
    existing_site = Path(os.environ.get("EXISTING_SITE_DIR", str(ROOT_DIR / "existing_site")))

    # 0. Preserve historical dated dashboards from gh-pages if checked out
    _restore_historical_site_dates(existing_site, ROOT_DIR / "reports")

    # 1. Sync Watchlist CSV (prefer private Google Apps Script bridge, fallback to CSV URL)
    remote_wl_csv = ROOT_DIR / "data" / "watchlist_remote.csv"
    synced_wl = False
    if gas_url and gas_secret:
        try:
            synced_wl = fetch_watchlist_csv_via_gas(gas_url, gas_secret, remote_wl_csv)
        except Exception as exc:
            logger.warning("GAS watchlist sync failed (%s); checking fallback.", exc)
    if not synced_wl and watchlist_csv_url:
        _download_watchlist_csv_url(watchlist_csv_url, remote_wl_csv)

    # 2. Gather macro briefings: GAS bridge -> IMAP -> Free first-hand Foreign/TW RSS feeds (zero quota!)
    macro_path = ROOT_DIR / "data" / "briefings" / f"{run_date}_macro.json"
    macro_path.parent.mkdir(parents=True, exist_ok=True)
    briefings: list[dict[str, str]] = []
    if gas_url and gas_secret:
        try:
            briefings = fetch_briefings_via_gas(gas_url, gas_secret)
        except Exception as exc:
            logger.warning("GAS briefing fetch failed (%s).", exc)
    elif gmail_addr and gmail_pwd:
        try:
            briefings = fetch_recent_briefings_imap(gmail_addr, gmail_pwd)
        except Exception as exc:
            logger.warning("IMAP briefing fetch failed (%s).", exc)

    if not briefings:
        try:
            logger.info("Fetching live first-hand foreign & Taiwan RSS news across 3 pillars...")
            briefings = fetch_rss_briefings(run_date)
        except Exception as exc:
            logger.warning("RSS briefing fetch failed (%s).", exc)

    if not briefings and gemini_key:
        try:
            logger.info("Fallback: Gemini API + Google Search Grounding...")
            briefings = research_daily_briefings_with_search(gemini_key, run_date)
        except Exception as exc:
            logger.warning("Gemini Search Grounding failed (%s); falling back to quantitative baseline.", exc)

    # 2b. Fetch daily public market observations for Li Zhenyu & You Tinghao (only fresh daily updates)
    expert_obs: dict[str, object] | None = None
    try:
        expert_obs = fetch_daily_expert_observations(run_date)
        expert_briefing = build_expert_briefing_for_gemini(expert_obs)
        if expert_briefing:
            briefings.append(expert_briefing)
    except Exception as exc:
        logger.warning("Daily expert observations fetch failed (%s); continuing.", exc)

    # Collect raw RSS article links across briefings so individual stocks can cite real source URLs
    collected_news_refs: list[dict[str, str]] = []
    for b in briefings:
        for it in b.get("items") or []:
            if it.get("url") and it.get("title"):
                collected_news_refs.append(it)

    if briefings and gemini_key:
        try:
            sector_map = load_sector_mapping(ROOT_DIR / "config" / "sector_mapping.yaml")
            macro_ctx = extract_macro_context_with_gemini(
                api_key=gemini_key,
                briefings=briefings,
                valid_themes=sector_map,
                run_date=run_date,
            )
            if collected_news_refs:
                macro_ctx["news_references"] = collected_news_refs[:80]
            if expert_obs:
                ai_exp_sums = macro_ctx.get("expert_summaries") or {}
                for ek in ("li_zhenyu", "you_tinghao"):
                    exp_entry = (expert_obs.get("experts") or {}).get(ek)
                    ai_txt = str(ai_exp_sums.get(ek) or "").strip()
                    if exp_entry and exp_entry.get("has_update") and ai_txt:
                        exp_entry["summary"] = ai_txt
                macro_ctx["expert_observations"] = expert_obs
            macro_path.write_text(json.dumps(macro_ctx, ensure_ascii=False, indent=2), encoding="utf-8")
            logger.info("Extracted macro context from %d briefing(s) (%d news links)", len(briefings), len(collected_news_refs))
        except Exception as exc:
            logger.warning("Macro extraction step failed (%s); falling back to quantitative baseline.", exc)
            if expert_obs:
                fallback_macro = {"date": run_date, "expert_observations": expert_obs}
                macro_path.write_text(json.dumps(fallback_macro, ensure_ascii=False, indent=2), encoding="utf-8")
            else:
                macro_path = None
    else:
        logger.info("Briefings or GEMINI_API_KEY not available; running quantitative baseline.")
        if expert_obs and not macro_path.exists():
            macro_path.write_text(
                json.dumps({"date": run_date, "expert_observations": expert_obs}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        macro_path = macro_path if macro_path.exists() else None

    # 3. Run full TW/US quantitative screening pipeline
    outputs = run_pipeline(
        macro_path=macro_path,
        markets=["TW", "US"],
        quick_test=os.environ.get("QUICK_TEST", "").lower() == "true",
        no_gdrive_sync=True,  # Cloud runner uses GAS bridge, WATCHLIST_CSV_URL, or config/watchlist.yaml
        run_date=run_date,
    )

    # 4. Generate Traditional Chinese AI commentary via Gemini API & re-render reports + site/
    sel_path = outputs["json"]
    report_data = json.loads(sel_path.read_text(encoding="utf-8"))
    if gemini_key:
        try:
            commentary = generate_commentary_with_gemini(gemini_key, report_data)
            comm_path = sel_path.parent / "commentary.json"
            comm_path.write_text(json.dumps(commentary, ensure_ascii=False, indent=2), encoding="utf-8")
            outputs = render_all_reports(report_data, sel_path.parent, commentary_path=comm_path)
            logger.info("Applied Gemini AI qualitative commentary")
        except Exception as exc:
            logger.warning("Gemini commentary generation failed (%s); keeping quantitative summaries.", exc)

    # Ensure site/ includes today + all preserved historical dates + accumulated score_history.json
    site_res = build_static_site(
        ROOT_DIR / "reports",
        ROOT_DIR / "site",
        existing_site_dir=existing_site if existing_site.exists() else None,
    )
    logger.info("Static site ready with %d dates: %s", len(site_res["dates"]), site_res["dates"][:5])

    # 5. Send HTML Daily Report directly to Gmail (prefer GAS bridge, fallback to SMTP)
    html_body = outputs["email_html"].read_text(encoding="utf-8")
    subject = f"【AI選股日報】{run_date} 台美股雙軌綜合選股與追蹤健檢"
    if gas_url and gas_secret:
        try:
            send_email_via_gas(gas_url, gas_secret, subject, html_body)
        except Exception as exc:
            logger.warning("GAS email delivery failed: %s", exc)
    elif gmail_addr and gmail_pwd:
        try:
            send_html_email_smtp(gmail_addr, gmail_pwd, subject, html_body)
        except Exception as exc:
            logger.warning("SMTP email delivery failed: %s", exc)
    else:
        logger.info("No email bridge or SMTP credentials set; skipping email delivery.")


if __name__ == "__main__":
    main()
