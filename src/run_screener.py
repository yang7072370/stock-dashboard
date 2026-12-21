"""Main CLI entry point for the TW/US Dual-Track Stock Screener."""

from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from src.analysis.four_masters import evaluate_four_masters
from src.analysis.macro_schema import (
    build_theme_stock_recommendations,
    extract_explicit_tickers,
    load_macro_context,
    load_sector_mapping,
)
from src.analysis.scoring import backcompute_recent_history, evaluate_stock
from src.analysis.technical import compute_technical_metrics
from src.data.cache_db import MarketCacheDB
from src.data.macro_indicators import fetch_macro_indicators
from src.data.stock_news import fetch_stock_news_batch
from src.data.tw_fetcher import (
    batch_download_prices,
    enrich_tw_chips_with_finmind,
    fetch_tw_universe_and_fundamentals,
    fetch_twse_chips_history,
)
from src.data.us_fetcher import fetch_us_fundamentals_batch, fetch_us_universe
from src.data.watchlist_sync import load_watchlist
from src.report.github_publisher import publish_from_env
from src.report.renderer import render_all_reports

ROOT_DIR = Path(__file__).resolve().parent.parent

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("screener")


def run_pipeline(
    macro_path: Path | None,
    markets: list[str],
    quick_test: bool = False,
    no_gdrive_sync: bool = False,
    commentary_path: Path | None = None,
    run_date: str | None = None,
) -> dict[str, Path]:
    settings = yaml.safe_load((ROOT_DIR / "config" / "settings.yaml").read_text(encoding="utf-8"))
    sector_mapping = load_sector_mapping(ROOT_DIR / "config" / "sector_mapping.yaml")
    macro_ctx = load_macro_context(macro_path)

    date_str = run_date or macro_ctx.get("date") or datetime.now().strftime("%Y-%m-%d")
    db = MarketCacheDB(ROOT_DIR / settings["cache"]["db_path"])
    report_dir = ROOT_DIR / settings["report"]["output_dir"] / date_str
    report_dir.mkdir(parents=True, exist_ok=True)

    # Extract tickers explicitly mentioned in Gmail daily briefings
    briefing_tw_codes, briefing_us_tickers = extract_explicit_tickers(macro_ctx)

    # First pass watchlist load (before TW exchange map) to know extra codes to include
    remote_csv = ROOT_DIR / "data" / "watchlist_remote.csv"
    wl_init = load_watchlist(
        local_yaml_path=ROOT_DIR / "config" / "watchlist.yaml",
        remote_csv_path=remote_csv,
        gdrive_file_id=settings["report"].get("gdrive_watchlist_file_id", ""),
        attempt_sync=not no_gdrive_sync,
    )
    wl_tw_codes = {w.raw_code for w in wl_init["watch"] if w.market == "TW"}
    wl_us_tickers = {w.ticker for w in wl_init["watch"] if w.market == "US"}

    tw_evaluated: list[dict[str, Any]] = []
    us_evaluated: list[dict[str, Any]] = []
    tw_exchange_map: dict[str, str] = {}

    # ================= TAIWAN MARKET =================
    if "TW" in markets:
        tw_cfg = settings["universe"]["tw"]
        twse_n = 15 if quick_test else tw_cfg["twse_top_n"]
        tpex_n = 5 if quick_test else tw_cfg["tpex_top_n"]

        tw_universe, tw_exchange_map = fetch_tw_universe_and_fundamentals(
            db=db,
            twse_top_n=twse_n,
            tpex_top_n=tpex_n,
            min_price=tw_cfg["min_price"],
            min_daily_turnover=tw_cfg["min_daily_turnover"],
            extra_codes=wl_tw_codes | briefing_tw_codes,
        )

        # Reload watchlist with exact TWSE/TPEX suffix resolution (no extra gdrive call)
        wl_info = load_watchlist(
            local_yaml_path=ROOT_DIR / "config" / "watchlist.yaml",
            remote_csv_path=remote_csv,
            gdrive_file_id="",
            tw_exchange_map=tw_exchange_map,
            attempt_sync=False,
        )
        wl_lookup = {w.ticker: w for w in wl_info["watch"]}
        exclude_set = wl_info["exclude"]

        # Fetch TWSE institutional & margin history (12 trading days so 10-day backcompute has rolling chips)
        fetch_twse_chips_history(db, lookback_trading_days=3 if quick_test else 12)

        tw_tickers = [r["ticker"] for r in tw_universe if r["ticker"] not in exclude_set]
        batch_download_prices(
            db,
            tw_tickers + ["^TWII"],
            chunk_size=60,
            price_ttl_hours=settings["cache"]["price_ttl_hours"],
        )

        tw_bench = db.load_prices("^TWII")
        tw_funds = db.get_fundamentals(tw_tickers)

        # Enrich OTC & watchlist stocks missing T86 institutional data via FinMind free tier
        otc_and_wl = [
            r["code"]
            for r in tw_universe
            if r["ticker"] not in exclude_set and (r["exchange"] == "TPEX" or r["ticker"] in wl_lookup)
        ]
        enrich_limit = 5 if quick_test else tw_cfg.get("finmind_enrich_top_n", 40)
        enrich_tw_chips_with_finmind(db, otc_and_wl[:enrich_limit])

        for meta in tw_universe:
            t = meta["ticker"]
            if t in exclude_set:
                continue
            pdf = db.load_prices(t)
            cdf = db.load_tw_chips(meta["code"])
            wl_item = wl_lookup.get(t)
            res = evaluate_stock(
                stock_meta=meta,
                price_df=pdf,
                benchmark_df=tw_bench,
                fund=tw_funds.get(t),
                tw_chips_df=cdf,
                macro_ctx=macro_ctx,
                sector_mapping=sector_mapping,
                scoring_cfg=settings["scoring"],
                is_watchlist=wl_item is not None,
                watchlist_note=wl_item.note if wl_item else "",
            )
            if res:
                tw_evaluated.append(res)
    else:
        wl_info = wl_init
        wl_lookup = {w.ticker: w for w in wl_info["watch"]}
        exclude_set = wl_info["exclude"]

    # ================= US MARKET =================
    if "US" in markets:
        us_cfg = settings["universe"]["us"]
        us_universe = fetch_us_universe(
            db=db,
            include_sp500=us_cfg["include_sp500"],
            include_nasdaq100=us_cfg["include_nasdaq100"],
            ttl_days=settings["cache"]["universe_ttl_days"],
            extra_tickers=wl_us_tickers | briefing_us_tickers,
        )
        if quick_test:
            must_keep = wl_us_tickers | briefing_us_tickers | {"AAPL", "MSFT", "NVDA", "GOOGL", "TSLA", "META", "AMZN", "AVGO", "JPM", "LMT", "CRWD", "XOM", "MU", "ORCL", "LLY"}
            us_universe = [r for r in us_universe if r["ticker"] in must_keep][:25]

        us_tickers = [r["ticker"] for r in us_universe if r["ticker"] not in exclude_set]
        batch_download_prices(
            db,
            us_tickers + ["SPY"],
            chunk_size=70,
            price_ttl_hours=settings["cache"]["price_ttl_hours"],
        )

        us_bench = db.load_prices("SPY")

        # Stage 1 Funnel: fast technical prescreen across all ~515 US stocks
        stage1_ranked: list[tuple[float, float, dict[str, Any]]] = []
        price_cache_mem: dict[str, Any] = {}
        for meta in us_universe:
            t = meta["ticker"]
            if t in exclude_set:
                continue
            pdf = db.load_prices(t)
            tech = compute_technical_metrics(pdf, us_bench)
            if tech is None:
                continue
            if t not in wl_lookup and t not in briefing_us_tickers:
                if tech["close"] < us_cfg["min_price"] or tech["avg_dollar_vol_20d"] < us_cfg["min_avg_dollar_vol"]:
                    continue
            price_cache_mem[t] = pdf
            stage1_ranked.append((tech["swing_tech_score"], tech["core_tech_score"], meta))

        # Select top candidates from both tracks + watchlist + briefing tickers for Stage 2 fundamental fetch
        deep_n = 25 if quick_test else us_cfg.get("fundamental_deep_top_n", 120)
        by_swing = [m["ticker"] for _, _, m in sorted(stage1_ranked, key=lambda x: x[0], reverse=True)[: deep_n // 2]]
        by_core = [m["ticker"] for _, _, m in sorted(stage1_ranked, key=lambda x: x[1], reverse=True)[: deep_n // 2]]
        stage2_tickers = list(dict.fromkeys(list(wl_us_tickers) + list(briefing_us_tickers) + by_swing + by_core))

        us_funds = fetch_us_fundamentals_batch(
            db=db,
            tickers=stage2_tickers,
            ttl_days=settings["cache"]["fundamental_ttl_days"],
            max_workers=8,
        )
        # Also load any older cached fundamentals for the remaining US stocks so full universe gets scored
        all_cached_us_funds = db.get_fundamentals([m["ticker"] for _, _, m in stage1_ranked])
        all_cached_us_funds.update(us_funds)

        for _, _, meta in stage1_ranked:
            t = meta["ticker"]
            wl_item = wl_lookup.get(t)
            res = evaluate_stock(
                stock_meta=meta,
                price_df=price_cache_mem[t],
                benchmark_df=us_bench,
                fund=all_cached_us_funds.get(t),
                tw_chips_df=None,
                macro_ctx=macro_ctx,
                sector_mapping=sector_mapping,
                scoring_cfg=settings["scoring"],
                is_watchlist=wl_item is not None,
                watchlist_note=wl_item.note if wl_item else "",
            )
            if res:
                us_evaluated.append(res)

    top_n = settings["report"]["top_n_per_track"]

    def _rank(items: list[dict[str, Any]], key: str, pass_key: str) -> list[dict[str, Any]]:
        passed = [x for x in items if x[pass_key]]
        pool = passed if len(passed) >= 5 else items
        return sorted(pool, key=lambda x: x[key], reverse=True)[:top_n]

    tw_swing = _rank(tw_evaluated, "swing_score", "swing_pass")
    tw_core = _rank(tw_evaluated, "core_score", "core_pass")
    us_swing = _rank(us_evaluated, "swing_score", "swing_pass")
    us_core = _rank(us_evaluated, "core_score", "core_pass")

    watchlist_results = [x for x in (tw_evaluated + us_evaluated) if x["is_watchlist"]]
    # Keep user's original watchlist ordering
    wl_order = {w.ticker: i for i, w in enumerate(wl_info["watch"])}
    watchlist_results.sort(key=lambda x: wl_order.get(x["ticker"], 999))

    # Collect primary selected stocks (Watchlist + Top 12 per track)
    selected_tickers: dict[str, dict[str, Any]] = {}
    for bucket in (watchlist_results, tw_swing, tw_core, us_swing, us_core):
        for item in bucket:
            selected_tickers.setdefault(item["ticker"], item)

    # Identify per-theme TW & US recommended stocks BEFORE Four Masters & 10-day backcompute
    # so even "extra attention" picks not in Top 12 get full 4-dimension + 4-master trend charts
    eval_by_ticker: dict[str, dict[str, Any]] = {s["ticker"]: s for s in (tw_evaluated + us_evaluated)}
    theme_recommendations = build_theme_stock_recommendations(
        macro_ctx=macro_ctx,
        sector_mapping=sector_mapping,
        tw_evaluated=tw_evaluated,
        us_evaluated=us_evaluated,
        selected_tickers=set(selected_tickers.keys()),
        top_k_per_market=3,
    )

    theme_extra_stocks: dict[str, dict[str, Any]] = {}
    for rec_info in theme_recommendations.values():
        for mk in ("tw", "us"):
            for p in rec_info.get(mk) or []:
                t = p["ticker"]
                if t not in selected_tickers and t in eval_by_ticker:
                    theme_extra_stocks[t] = eval_by_ticker[t]

    # Enrich any US extra-attention theme picks that were outside Stage 2 deep fundamental fetch
    if "US" in markets and theme_extra_stocks:
        extra_us = [t for t, s in theme_extra_stocks.items() if s.get("market") == "US"]
        if extra_us:
            cached_extra_f = db.get_fundamentals(extra_us)
            missing_us = [t for t in extra_us if not cached_extra_f.get(t)]
            if missing_us:
                fresh_extra_f = fetch_us_fundamentals_batch(
                    db=db,
                    tickers=missing_us,
                    ttl_days=settings["cache"]["fundamental_ttl_days"],
                    max_workers=4,
                )
                us_bench_ref = db.load_prices("SPY")
                for t in missing_us:
                    f_new = fresh_extra_f.get(t)
                    if not f_new:
                        continue
                    orig = theme_extra_stocks[t]
                    re_ev = evaluate_stock(
                        stock_meta=orig,
                        price_df=db.load_prices(t),
                        benchmark_df=us_bench_ref,
                        fund=f_new,
                        tw_chips_df=None,
                        macro_ctx=macro_ctx,
                        sector_mapping=sector_mapping,
                        scoring_cfg=settings["scoring"],
                        is_watchlist=orig.get("is_watchlist", False),
                        watchlist_note=orig.get("watchlist_note", ""),
                    )
                    if re_ev:
                        theme_extra_stocks[t] = re_ev
                        eval_by_ticker[t] = re_ev

    # Fetch live macro anchors (10Y Yield, DXY, TW Business Cycle Light, US ISM PMI)
    # and run Four Investment Masters evaluation across Watchlist + Top 12 + Theme Extra Picks
    macro_indicators = fetch_macro_indicators(ROOT_DIR / "config" / "macro_indicators.yaml")
    fm_weights = settings.get("scoring", {}).get("four_masters")
    fm_cache: dict[str, dict[str, Any]] = {}
    for bucket in (watchlist_results, tw_swing, tw_core, us_swing, us_core):
        for item in bucket:
            t = item["ticker"]
            if t not in fm_cache:
                fm_cache[t] = evaluate_four_masters(item, macro_indicators, weights_cfg=fm_weights)
            item["four_masters"] = fm_cache[t]

    for t, item in theme_extra_stocks.items():
        if t not in fm_cache:
            fm_cache[t] = evaluate_four_masters(item, macro_indicators, weights_cfg=fm_weights)
        item["four_masters"] = fm_cache[t]

    # Sync enriched scores & compact four_masters onto every theme recommendation pick
    for rec_info in theme_recommendations.values():
        for mk in ("tw", "us"):
            for p in rec_info.get(mk) or []:
                t = p["ticker"]
                src_item = selected_tickers.get(t) or theme_extra_stocks.get(t) or eval_by_ticker.get(t)
                if src_item:
                    p["swing_score"] = round(float(src_item.get("swing_score") or p.get("swing_score") or 0.0), 1)
                    p["core_score"] = round(float(src_item.get("core_score") or p.get("core_score") or 0.0), 1)
                    p["scores"] = dict(src_item.get("scores") or {})
                    fm = fm_cache.get(t) or src_item.get("four_masters")
                    if fm and fm.get("scores"):
                        p["four_masters"] = {
                            "scores": fm["scores"],
                            "swing_confidence_pct": fm.get("swing_confidence_pct"),
                            "core_confidence_pct": fm.get("core_confidence_pct"),
                            "stage_tag": fm.get("stage_tag", ""),
                            "allocation_hint": fm.get("allocation_hint", ""),
                        }

    # Backcompute recent 10 trading days of scores for selected + theme extra stocks
    backcomputed_map: dict[str, dict[str, Any]] = {}
    all_history_targets: dict[str, dict[str, Any]] = {**selected_tickers, **theme_extra_stocks}

    tw_bench_bc = db.load_prices("^TWII") if "TW" in markets else None
    us_bench_bc = db.load_prices("SPY") if "US" in markets else None
    all_sel_funds = db.get_fundamentals(list(all_history_targets.keys()))

    for t, item in all_history_targets.items():
        pdf = db.load_prices(t)
        is_tw = item["market"] == "TW"
        cdf = db.load_tw_chips(item["code"], limit_days=20) if is_tw else None
        recs = backcompute_recent_history(
            stock_meta=item,
            price_df=pdf,
            benchmark_df=tw_bench_bc if is_tw else us_bench_bc,
            fund=all_sel_funds.get(t),
            tw_chips_df=cdf,
            macro_ctx=macro_ctx,
            sector_mapping=sector_mapping,
            scoring_cfg=settings["scoring"],
            macro_indicators=macro_indicators,
            fm_weights=fm_weights,
            lookback_days=10,
        )
        if recs:
            backcomputed_map[t] = {
                "code": item.get("code", t.split(".")[0]),
                "name": item.get("name", t),
                "market": item["market"],
                "records": recs,
            }

    # Fetch company-specific news, outlook & material announcement links for primary selected stocks
    company_news_map = fetch_stock_news_batch(list(selected_tickers.values()), max_workers=10, max_items=3)
    for bucket in (watchlist_results, tw_swing, tw_core, us_swing, us_core):
        for item in bucket:
            if item["ticker"] in company_news_map:
                item["reference_links"] = company_news_map[item["ticker"]]

    if backcomputed_map:
        (report_dir / "backcomputed_history.json").write_text(
            json.dumps(backcomputed_map, ensure_ascii=False), encoding="utf-8"
        )
        logger.info(
            "Backcomputed 10-day prior trend history for %d stocks (%d primary + %d theme extra)",
            len(backcomputed_map),
            len(selected_tickers),
            len(theme_extra_stocks),
        )

    report_data = {
        "run_date": date_str,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "watchlist_source": wl_init["source"],
        "gdrive_watchlist_url": settings["report"].get("gdrive_watchlist_url", ""),
        "mobile_dashboard_url": settings["report"].get("mobile_dashboard_url", ""),
        "local_dashboard_path": str(report_dir / "dashboard.html"),
        "email_top_n": settings["report"].get("email_top_n", 6),
        "stats": {
            "tw_scanned": len(tw_evaluated),
            "us_scanned": len(us_evaluated),
        },
        "macro": macro_ctx,
        "macro_indicators": macro_indicators,
        "theme_recommendations": theme_recommendations,
        "executive_overview": "",
        "watchlist": watchlist_results,
        "tw_swing": tw_swing,
        "tw_core": tw_core,
        "us_swing": us_swing,
        "us_core": us_core,
    }

    outputs = render_all_reports(report_data, report_dir, commentary_path=commentary_path)
    logger.info("Reports written to %s", report_dir)
    return outputs


def main() -> None:
    parser = argparse.ArgumentParser(description="TW/US Dual-Track Stock Screener")
    parser.add_argument("--macro", type=str, default=None, help="Path to macro_context.json")
    parser.add_argument("--markets", nargs="+", default=["TW", "US"], choices=["TW", "US"])
    parser.add_argument("--date", type=str, default=None, help="Override report date (YYYY-MM-DD)")
    parser.add_argument("--quick-test", action="store_true", help="Run fast smoke test on ~20 stocks per market")
    parser.add_argument("--no-gdrive-sync", action="store_true", help="Skip live Google Drive watchlist export")
    parser.add_argument("--commentary", type=str, default=None, help="Path to commentary.json for qualitative notes")
    parser.add_argument("--render-only", type=str, default=None, help="Re-render from existing selection_data.json")
    parser.add_argument("--publish", action="store_true", help="Publish static site/ to GitHub Pages after rendering")
    args = parser.parse_args()

    if args.render_only:
        sel_path = Path(args.render_only)
        data = json.loads(sel_path.read_text(encoding="utf-8"))
        settings = yaml.safe_load((ROOT_DIR / "config" / "settings.yaml").read_text(encoding="utf-8"))
        if settings.get("report", {}).get("mobile_dashboard_url"):
            data["mobile_dashboard_url"] = settings["report"]["mobile_dashboard_url"]
        if not data.get("macro_indicators"):
            data["macro_indicators"] = fetch_macro_indicators(ROOT_DIR / "config" / "macro_indicators.yaml")
        fm_weights = settings.get("scoring", {}).get("four_masters")
        fm_cache: dict[str, dict[str, Any]] = {}
        for bname in ("watchlist", "tw_swing", "tw_core", "us_swing", "us_core"):
            for item in data.get(bname) or []:
                t = item["ticker"]
                if not item.get("four_masters"):
                    if t not in fm_cache:
                        fm_cache[t] = evaluate_four_masters(item, data["macro_indicators"], weights_cfg=fm_weights)
                    item["four_masters"] = fm_cache[t]
        outputs = render_all_reports(
            data,
            sel_path.parent,
            commentary_path=Path(args.commentary) if args.commentary else None,
        )
        pub_res = publish_from_env(ROOT_DIR, commit_label=f"Update {data.get('run_date', 'dashboard')}") if args.publish else None
        if pub_res and pub_res.get("url") and data.get("mobile_dashboard_url") != pub_res["url"]:
            data["mobile_dashboard_url"] = pub_res["url"]
            outputs = render_all_reports(
                data,
                sel_path.parent,
                commentary_path=Path(args.commentary) if args.commentary else None,
            )
            publish_from_env(ROOT_DIR, commit_label=f"Update URL {data.get('run_date', 'dashboard')}")
        print("Re-rendered:", {k: str(v) for k, v in outputs.items()}, "Publish:", pub_res)
        return

    outputs = run_pipeline(
        macro_path=Path(args.macro) if args.macro else None,
        markets=args.markets,
        quick_test=args.quick_test,
        no_gdrive_sync=args.no_gdrive_sync,
        commentary_path=Path(args.commentary) if args.commentary else None,
        run_date=args.date,
    )
    pub_res = publish_from_env(ROOT_DIR, commit_label=f"Daily update {args.date or datetime.now().strftime('%Y-%m-%d')}") if args.publish else None
    result_out = {k: str(v) for k, v in outputs.items()}
    if pub_res:
        result_out["published_url"] = pub_res["url"]
    print(json.dumps(result_out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
