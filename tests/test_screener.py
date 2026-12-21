"""Unit tests for technical, chips, fundamental, macro, watchlist, and report rendering."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from src.analysis.chips import compute_tw_chips_metrics, compute_us_chips_metrics
from src.analysis.fundamental import compute_fundamental_metrics
from src.analysis.macro_schema import compute_macro_adjustment, load_sector_mapping
from src.analysis.scoring import evaluate_stock
from src.analysis.technical import compute_technical_metrics
from src.data.watchlist_sync import normalize_ticker, parse_watchlist_csv
from src.report.renderer import render_all_reports

ROOT = Path(__file__).resolve().parent.parent


def _make_price_df(n: int = 240, start: float = 100.0, drift: float = 0.002) -> pd.DataFrame:
    dates = pd.bdate_range("2025-12-01", periods=n)
    close = start * np.cumprod(1.0 + np.full(n, drift))
    high = close * 1.015
    low = close * 0.985
    vol = np.full(n, 2_000_000.0)
    vol[-1] = 3_500_000.0
    return pd.DataFrame(
        {"Open": close * 0.995, "High": high, "Low": low, "Close": close, "Volume": vol},
        index=dates,
    )


def test_technical_uptrend_and_short_series():
    up = _make_price_df(240, 100.0, 0.0025)
    bench = _make_price_df(240, 100.0, 0.0005)
    res = compute_technical_metrics(up, bench)
    assert res is not None
    assert res["swing_tech_score"] >= 70.0
    assert res["core_tech_score"] >= 70.0
    assert res["support"] < res["close"] < res["resistance"]
    assert res["rs_20d_pct"] > 0

    short_df = _make_price_df(10)
    assert compute_technical_metrics(short_df, bench) is None


def test_tw_and_us_chips():
    chips_df = pd.DataFrame(
        {
            "trade_date": [f"2026-12-0{i}" for i in range(1, 6)],
            "foreign_net": [500_000, 600_000, 700_000, 800_000, 900_000],
            "trust_net": [200_000, 250_000, 300_000, 350_000, 400_000],
            "dealer_net": [50_000, 0, 10_000, 20_000, 30_000],
            "total_inst_net": [750_000, 850_000, 1_010_000, 1_170_000, 1_330_000],
            "margin_balance": [10000, 9900, 9800, 9600, 9400],
            "margin_change": [-100, -100, -100, -200, -200],
            "short_balance": [2000, 2000, 2100, 2100, 2200],
            "short_change": [0, 0, 100, 0, 100],
        }
    )
    price_df = _make_price_df(30)
    tw_res = compute_tw_chips_metrics(chips_df, price_df)
    assert tw_res["chips_score"] >= 80.0
    assert tw_res["trust_streak"] == 5
    assert tw_res["foreign_streak"] == 5

    us_res = compute_us_chips_metrics(
        {
            "inst_ownership_pct": 82.0,
            "short_pct_float": 1.8,
            "recommendation_mean": 1.6,
            "analyst_count": 35,
            "target_upside_pct": 22.0,
            "insider_net_buys": 3,
        }
    )
    assert us_res["chips_score"] >= 85.0


def test_fundamental_hawkish_sensitivity():
    strong_us = {
        "pe": 22.0,
        "forward_pe": 19.0,
        "peg": 1.2,
        "roe": 28.0,
        "operating_margin": 31.0,
        "rev_yoy": 24.0,
        "earnings_growth": 26.0,
        "fcf_yield": 5.2,
        "debt_to_equity": 35.0,
        "eps": 8.5,
    }
    weak_high_debt = {
        "pe": 85.0,
        "forward_pe": 70.0,
        "roe": 4.0,
        "operating_margin": 3.0,
        "rev_yoy": -10.0,
        "fcf_yield": -2.0,
        "debt_to_equity": 260.0,
        "eps": -1.2,
    }
    s_res = compute_fundamental_metrics("US", strong_us, rate_direction="hawkish")
    w_res = compute_fundamental_metrics("US", weak_high_debt, rate_direction="hawkish")
    assert s_res["fundamental_score"] >= 85.0
    assert s_res["positive_eps"] is True
    assert w_res["fundamental_score"] <= 30.0
    assert w_res["positive_eps"] is False


def test_macro_adjustment_and_clamping():
    sector_map = load_sector_mapping(ROOT / "config" / "sector_mapping.yaml")
    macro_ctx = {
        "theme_adjustments": [
            {"theme": "defense_aerospace", "score_delta": 12, "reason": "NDAA"},
            {"theme": "cybersecurity", "score_delta": 10, "reason": "Vite CVE"},
        ],
        "explicit_tickers": [{"ticker": "LMT", "sentiment": "positive", "note": "軍售推進"}],
    }
    adj = compute_macro_adjustment(
        "LMT", "US", "Industrials", "Aerospace & Defense", "Lockheed Martin", macro_ctx, sector_map, "swing"
    )
    assert adj.score_delta == 15.0  # Clamped at +15
    assert adj.explicit_note == "軍售推進"


def test_watchlist_csv_parsing(tmp_path: Path):
    csv_file = tmp_path / "wl.csv"
    csv_file.write_text(
        "market,ticker,name,action,note\n"
        "TW,2330,台積電,watch,核心持股\n"
        "TW,8299,群聯,watch,記憶體\n"
        "US,BRK.B,Berkshire,watch,防禦\n"
        "US,SMCI,SuperMicro,exclude,排除\n",
        encoding="utf-8",
    )
    watch, excl = parse_watchlist_csv(csv_file, tw_exchange_map={"2330": "TWSE", "8299": "TPEX"})
    tickers = [w.ticker for w in watch]
    assert tickers == ["2330.TW", "8299.TWO", "BRK-B"]
    assert "SMCI" in excl
    assert normalize_ticker("TW", "2330", {"2330": "TWSE"}) == ("2330.TW", "2330")


def test_evaluate_and_render(tmp_path: Path):
    import yaml

    settings = yaml.safe_load((ROOT / "config" / "settings.yaml").read_text(encoding="utf-8"))
    sector_map = load_sector_mapping(ROOT / "config" / "sector_mapping.yaml")
    pdf = _make_price_df(240, 100.0, 0.002)
    bench = _make_price_df(240, 100.0, 0.0005)
    stock = evaluate_stock(
        stock_meta={"ticker": "GOOGL", "code": "GOOGL", "market": "US", "name": "Alphabet", "sector": "Communication Services", "sub_industry": "Interactive Media & Services"},
        price_df=pdf,
        benchmark_df=bench,
        fund={"pe": 22.0, "forward_pe": 20.0, "roe": 30.0, "operating_margin": 32.0, "rev_yoy": 15.0, "fcf_yield": 4.2, "inst_ownership_pct": 80.0, "recommendation_mean": 1.6, "analyst_count": 40, "target_upside_pct": 18.0, "eps": 7.5},
        tw_chips_df=None,
        macro_ctx={"market_regime": {"rate_direction": "hawkish", "key_summary": "測試"}, "theme_adjustments": [], "explicit_tickers": [], "upcoming_events": []},
        sector_mapping=sector_map,
        scoring_cfg=settings["scoring"],
        is_watchlist=True,
        watchlist_note="核心關注",
    )
    assert stock is not None
    report_data = {
        "run_date": "2026-12-14",
        "generated_at": "2026-12-14 08:15:00",
        "watchlist_source": "gdrive_sheet_live",
        "gdrive_watchlist_url": "https://example.com",
        "local_dashboard_path": str(tmp_path / "dashboard.html"),
        "email_top_n": 6,
        "stats": {"tw_scanned": 1, "us_scanned": 1},
        "macro": {"sources": ["晨報"], "market_regime": {"rate_direction": "hawkish", "us_stance": "cautious", "tw_stance": "divergent", "key_summary": "測試總結"}, "theme_adjustments": [], "upcoming_events": ["12/17 台灣央行"]},
        "executive_overview": "測試總覽",
        "watchlist": [stock],
        "tw_swing": [],
        "tw_core": [],
        "us_swing": [stock],
        "us_core": [stock],
    }
    outputs = render_all_reports(report_data, tmp_path)
    assert outputs["dashboard"].exists() and "GOOGL" in outputs["dashboard"].read_text(encoding="utf-8")
    assert outputs["markdown"].exists() and "Alphabet" in outputs["markdown"].read_text(encoding="utf-8")
    assert outputs["email_html"].exists() and "GOOGL" in outputs["email_html"].read_text(encoding="utf-8")


def test_github_publisher_mocked(tmp_path: Path):
    from unittest.mock import MagicMock

    from src.report.github_publisher import GitHubPagesPublisher, git_blob_sha, load_dotenv

    env_file = tmp_path / ".env"
    env_file.write_text("GITHUB_OWNER=alice\nGITHUB_TOKEN=ghp_test123\n", encoding="utf-8")
    parsed = load_dotenv(env_file)
    assert parsed["GITHUB_OWNER"] == "alice"
    assert parsed["GITHUB_TOKEN"] == "ghp_test123"

    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("<h1>Hello</h1>", encoding="utf-8")
    (site / "dates.json").write_text('{"dates":["2026-12-14"]}', encoding="utf-8")

    unchanged_sha = git_blob_sha(b"<h1>Hello</h1>")
    session = MagicMock()
    session.headers = {}

    def fake_get(url, **kwargs):
        resp = MagicMock()
        if url.endswith("/repos/alice/stock-dashboard"):
            resp.status_code = 200
            resp.json.return_value = {"name": "stock-dashboard"}
        elif url.endswith("/contents/index.html"):
            resp.status_code = 200
            resp.json.return_value = {"sha": unchanged_sha}
        elif url.endswith("/pages"):
            resp.status_code = 200
            resp.json.return_value = {"html_url": "https://alice.github.io/stock-dashboard/"}
        else:
            resp.status_code = 404
        return resp

    put_resp = MagicMock()
    put_resp.status_code = 201
    session.get.side_effect = fake_get
    session.put.return_value = put_resp

    pub = GitHubPagesPublisher(token="ghp_test123", owner="alice", repo="stock-dashboard", session=session)
    res = pub.publish_directory(site)
    assert res["url"] == "https://alice.github.io/stock-dashboard/"
    assert res["stats"]["unchanged"] == 1
    assert res["stats"]["created"] == 2  # .nojekyll + dates.json


def test_external_stock_links(tmp_path: Path):
    from src.report.renderer import build_external_links

    twse = build_external_links({"market": "TW", "code": "2330", "ticker": "2330.TW", "exchange": "TWSE"})
    assert twse["primary"] == "https://tw.tradingview.com/symbols/TWSE-2330/"
    assert twse["chart"] == "https://tw.tradingview.com/chart/?symbol=TWSE:2330"
    assert twse["secondary"] == "https://tw.stock.yahoo.com/quote/2330.TW/technical-analysis"

    tpex = build_external_links({"market": "TW", "code": "8299", "ticker": "8299.TWO", "exchange": "TPEX"})
    assert tpex["primary"] == "https://tw.tradingview.com/symbols/TPEX-8299/"
    assert tpex["chart"] == "https://tw.tradingview.com/chart/?symbol=TPEX:8299"
    assert tpex["secondary"] == "https://tw.stock.yahoo.com/quote/8299.TWO/technical-analysis"

    us_cls = build_external_links({"market": "US", "code": "BRK-B", "ticker": "BRK-B"})
    assert us_cls["primary"] == "https://tw.tradingview.com/symbols/BRK.B/"
    assert us_cls["chart"] == "https://tw.tradingview.com/chart/?symbol=BRK.B"
    assert us_cls["secondary"] == "https://finance.yahoo.com/quote/BRK-B/"

    # Verify rendered HTML isolates link click from detail expansion
    report_data = {
        "run_date": "2026-12-15",
        "generated_at": "2026-12-15 08:15:00",
        "watchlist_source": "local_yaml",
        "gdrive_watchlist_url": "https://example.com",
        "local_dashboard_path": str(tmp_path / "dashboard.html"),
        "email_top_n": 6,
        "stats": {"tw_scanned": 1, "us_scanned": 1},
        "macro": {"sources": [], "market_regime": {"rate_direction": "neutral", "key_summary": "test"}, "theme_adjustments": [], "upcoming_events": []},
        "executive_overview": "",
        "watchlist": [
            {
                "ticker": "2330.TW", "code": "2330", "market": "TW", "name": "台積電", "sector": "半導體業",
                "exchange": "TWSE", "is_watchlist": True, "watchlist_note": "",
                "swing_score": 60, "core_score": 80,
                "scores": {"swing_tech": 55, "core_tech": 70, "chips": 60, "fundamental": 95, "macro_swing": 6, "macro_core": 5},
                "macro": {"themes_swing": [], "themes_core": []},
                "technical": {"close": 2050, "change_1d_pct": 1.0, "ma20": 2000, "ma60": 1950, "rsi14": 55, "rvol": 1.1, "rs_20d_pct": 2.0, "support": 1960, "resistance": 2200, "stop_ref": 1900},
                "chips": {}, "fundamental": {"summary": {}}, "auto_summary": "test", "risk_flags": [], "ai_commentary": "",
            }
        ],
        "tw_swing": [], "tw_core": [], "us_swing": [], "us_core": [],
    }
    outs = render_all_reports(report_data, tmp_path)
    html = outs["dashboard"].read_text(encoding="utf-8")
    assert "https://tw.tradingview.com/symbols/TWSE-2330/" in html
    assert "https://tw.stock.yahoo.com/quote/2330.TW/technical-analysis" in html
    assert "event.stopPropagation()" in html
    assert 'target="_blank"' in html


def test_macro_indicators_parsers_and_four_masters(tmp_path: Path):
    from src.analysis.four_masters import evaluate_four_masters
    from src.data.macro_indicators import (
        compute_you_cycle_guidance,
        parse_tw_business_cycle_headlines,
        parse_us_ism_pmi_headlines,
    )

    tw = parse_tw_business_cycle_headlines(
        ["〈景氣燈號〉連11紅寫最長周期！10月續亮40分紅燈 國發會點名3大潛在風險"]
    )
    assert tw is not None
    assert tw["light"] == "紅燈"
    assert tw["score"] == 40
    assert "連11紅" in tw["streak_note"]

    pmi = parse_us_ism_pmi_headlines(
        ["November ISM manufacturing PMI comes in at 55.4, above estimates - CNBC"]
    )
    assert pmi is not None
    assert pmi["value"] == 55.4

    guid = compute_you_cycle_guidance("紅燈", 40, 55.4, 4.86)
    assert guid["tw"]["score"] == 2.0
    assert "35%" in guid["tw"]["allocation"]

    macro_ind = {
        "us_10y_yield": 4.86,
        "us_10y_change_20d_bps": 12.0,
        "dxy": 105.9,
        "dxy_change_20d": 0.8,
        "tw_cycle": {"light": "紅燈", "score": 40, "streak_note": "連11紅", "period": "10月"},
        "us_ism_pmi": {"value": 55.4, "period": "Nov"},
        "you_guidance": guid,
    }
    sample_stock = {
        "ticker": "2330.TW",
        "code": "2330",
        "market": "TW",
        "name": "台積電",
        "sector": "半導體業",
        "exchange": "TWSE",
        "is_watchlist": True,
        "watchlist_note": "核心持股",
        "swing_score": 78.0,
        "core_score": 86.0,
        "scores": {"swing_tech": 76.0, "core_tech": 82.0, "chips": 80.0, "fundamental": 96.0, "macro_swing": 6.0, "macro_core": 5.0},
        "macro": {"themes_swing": [], "themes_core": []},
        "technical": {
            "close": 2050.0, "change_1d_pct": 1.99, "ma20": 2000.0, "ma60": 1920.0, "ma200": 1750.0,
            "atr14": 45.0, "atr_pct": 2.2, "support": 1970.0, "resistance": 2120.0, "stop_ref": 1960.0,
            "rsi14": 58.0, "rvol": 1.3, "rs_20d_pct": 6.5, "bias_20d_pct": 2.5,
        },
        "chips": {"chips_score": 80.0},
        "fundamental": {"summary": {"pe": 24.0, "pb": 6.0, "rev_yoy": 42.0, "operating_margin": 44.0, "dividend_yield": 1.8}},
        "auto_summary": "基本面強勁",
        "risk_flags": [],
        "ai_commentary": "",
    }
    fm = evaluate_four_masters(sample_stock, macro_ind)
    for k in ("buffett", "livermore", "li_zhenyu", "you_tinghao"):
        assert 1.0 <= fm["scores"][k] <= 5.0
    assert 20.0 <= fm["swing_confidence_pct"] <= 100.0
    assert 20.0 <= fm["core_confidence_pct"] <= 100.0
    assert fm["swing_plan"]["entry"] and fm["swing_plan"]["stop_loss"] and fm["swing_plan"]["take_profit"]
    assert fm["one_liner"]

    # Verify rendered dashboard & markdown include Four Masters modal and 7-column table
    sample_stock["four_masters"] = fm
    report_data = {
        "run_date": "2026-12-16",
        "generated_at": "2026-12-16 08:15:00",
        "watchlist_source": "local_yaml",
        "gdrive_watchlist_url": "https://example.com",
        "local_dashboard_path": str(tmp_path / "dashboard.html"),
        "email_top_n": 6,
        "stats": {"tw_scanned": 1, "us_scanned": 0},
        "macro": {"sources": [], "market_regime": {"rate_direction": "hawkish", "key_summary": "test"}, "theme_adjustments": [], "upcoming_events": []},
        "macro_indicators": macro_ind,
        "executive_overview": "",
        "watchlist": [sample_stock],
        "tw_swing": [sample_stock],
        "tw_core": [sample_stock],
        "us_swing": [],
        "us_core": [],
    }
    outs = render_all_reports(report_data, tmp_path)
    html = outs["dashboard"].read_text(encoding="utf-8")
    md = outs["markdown"].read_text(encoding="utf-8")
    assert "mastersModal" in html
    assert "四專家策略總表" in html
    assert "台灣景氣對策信號燈" in html
    assert "四位投資專家綜合分析與價位預判" in md
    assert "預判進場價格區間" in md
    assert "trendModal" in html
    assert "openTrendModal" in html
    assert "score_history.json" in html
    assert "指標分數介紹與計算公式說明" in html


def test_stock_references_and_score_history_backfill(tmp_path: Path):
    import json
    from src.report.renderer import build_macro_card_links, build_stock_references
    from src.report.site_builder import build_score_history

    stock = {
        "ticker": "2330.TW",
        "code": "2330",
        "market": "TW",
        "name": "台積電",
        "sector": "半導體業",
        "exchange": "TWSE",
        "macro": {"themes_swing": ["AI 與先進半導體龍頭 (+6)"]},
        "reference_links": [
            {"category": "📢 重訊/公告", "label": "12/20 經濟日報｜台積電法說展望", "url": "https://example.com/tw-outlook", "source": "經濟日報"}
        ],
    }
    news = [
        {"source": "CNBC", "title": "TSMC 2330 expands advanced packaging capacity", "url": "https://example.com/tsmc", "pillar": "【前瞻科技與資安】"},
        {"source": "BBC", "title": "Fed signals higher rates on inflation data", "url": "https://example.com/fed", "pillar": "【國際地緣與美股】"},
    ]
    refs = build_stock_references(stock, news)
    # Must NOT emit generic Yahoo institutional/revenue metric tabs
    assert not any("institutional-trading" in r["url"] or r["url"].endswith("/revenue") for r in refs)
    assert any(r["url"] == "https://example.com/tw-outlook" for r in refs)
    assert any(r["url"] == "https://example.com/tsmc" for r in refs)
    assert any("重訊" in r["category"] for r in refs)

    card_links = build_macro_card_links(
        {
            "macro": {
                "news_references": news,
                "theme_adjustments": [
                    {
                        "theme": "semiconductors_ai_leaders",
                        "label": "AI 與先進半導體龍頭",
                        "direction": "tailwind",
                        "score_delta": 6,
                        "reason": "台積電擴充先進封裝產能，AI 需求續強",
                    },
                    {
                        "theme": "low_earth_orbit_satellite",
                        "label": "低軌衛星與太空通訊",
                        "direction": "tailwind",
                        "score_delta": 5,
                        "reason": "衛星組網加速",
                    },
                ],
                "upcoming_events": ["12/25 聯準會利率會議紀要", "12/26 美國失業金數據"],
            }
        }
    )
    assert len(card_links["executive_refs"]) >= 2
    assert len(card_links["regime_refs"]) >= 1
    assert len(card_links["theme_items"]) == 2
    assert card_links["theme_items"][0]["sources"][0]["url"] == "https://example.com/tsmc"
    assert card_links["theme_items"][1]["sources"][0]["url"].startswith("https://news.google.com/search?q=")
    assert len(card_links["event_items"]) == 2
    assert card_links["event_items"][0]["url"] == "https://example.com/fed"
    assert card_links["event_items"][1]["url"].startswith("https://news.google.com/search?q=")

    # Simulate archived gh-pages HTML from an older date + newer selection_data.json
    existing_site = tmp_path / "existing_site"
    (existing_site / "2026-12-16").mkdir(parents=True)
    archived_payload = {
        "run_date": "2026-12-16",
        "watchlist": [
            {
                "ticker": "2330.TW", "code": "2330", "name": "台積電", "market": "TW",
                "swing_score": 60.0, "core_score": 80.0,
                "technical": {"close": 2010.0},
                "scores": {"swing_tech": 55.0, "core_tech": 72.0, "chips": 50.0, "fundamental": 98.0, "macro_swing": 6.0, "macro_core": 5.0},
                "four_masters": {"swing_confidence_pct": 64.0, "core_confidence_pct": 75.0, "scores": {"buffett": 4.5, "livermore": 3.0, "li_zhenyu": 4.0, "you_tinghao": 2.0}},
            }
        ],
        "tw_swing": [], "tw_core": [], "us_swing": [], "us_core": [],
    }
    (existing_site / "2026-12-16" / "index.html").write_text(
        f"<script>\n  const REPORT_DATA = {json.dumps(archived_payload, ensure_ascii=False)};\n</script>",
        encoding="utf-8",
    )

    reports_root = tmp_path / "reports"
    (reports_root / "2026-12-17").mkdir(parents=True)
    newer_payload = {**archived_payload, "run_date": "2026-12-17"}
    newer_payload["watchlist"] = [{**archived_payload["watchlist"][0], "swing_score": 68.5}]
    (reports_root / "2026-12-17" / "selection_data.json").write_text(
        json.dumps(newer_payload, ensure_ascii=False), encoding="utf-8"
    )

    site_dir = tmp_path / "site"
    site_dir.mkdir()
    hist_path = build_score_history(reports_root, site_dir, existing_site_dir=existing_site)
    hist = json.loads(hist_path.read_text(encoding="utf-8"))
    recs = hist["stocks"]["2330.TW"]["records"]
    assert [r["d"] for r in recs] == ["2026-12-16", "2026-12-17"]
    assert recs[0]["b"] == 4.5
    assert recs[1]["swing"] == 68.5


def test_backcompute_recent_history_and_merge(tmp_path: Path):
    import json
    import yaml
    from src.analysis.scoring import backcompute_recent_history
    from src.report.site_builder import build_score_history

    settings = yaml.safe_load((ROOT / "config" / "settings.yaml").read_text(encoding="utf-8"))
    sector_map = load_sector_mapping(ROOT / "config" / "sector_mapping.yaml")
    pdf = _make_price_df(80, 50.0, 0.004)
    bench = _make_price_df(80, 100.0, 0.001)
    macro_ind = {
        "us_10y_yield": 4.86,
        "tw_cycle": {"light": "紅燈", "score": 40},
        "us_ism_pmi": {"value": 55.4},
        "you_guidance": {"tw": {"score": 2.0, "allocation": "35%～45%"}, "us": {"score": 2.5, "allocation": "50%～60%"}},
    }
    recs = backcompute_recent_history(
        stock_meta={"ticker": "1229.TW", "code": "1229", "market": "TW", "name": "聯華", "sector": "食品工業"},
        price_df=pdf,
        benchmark_df=bench,
        fund={"pe": 18.0, "rev_yoy": 15.0, "eps_quarterly": 1.2},
        tw_chips_df=None,
        macro_ctx={"market_regime": {"rate_direction": "hawkish"}, "theme_adjustments": [], "explicit_tickers": []},
        sector_mapping=sector_map,
        scoring_cfg=settings["scoring"],
        macro_indicators=macro_ind,
        lookback_days=5,
    )
    assert len(recs) == 5
    assert all(r["est"] is True and "b" in r and "swing" in r for r in recs)

    # Verify merge fills missing dates without overwriting a real captured snapshot
    reports_root = tmp_path / "reports"
    day_dir = reports_root / "2026-12-22"
    day_dir.mkdir(parents=True)
    real_date = recs[-1]["d"]
    (day_dir / "selection_data.json").write_text(
        json.dumps(
            {
                "run_date": real_date,
                "watchlist": [],
                "tw_swing": [
                    {
                        "ticker": "1229.TW", "code": "1229", "name": "聯華", "market": "TW",
                        "swing_score": 99.9, "core_score": 88.8, "technical": {"close": 60.0},
                        "scores": {"swing_tech": 90.0, "core_tech": 85.0, "chips": 80.0, "fundamental": 85.0, "macro_swing": 0.0, "macro_core": 0.0},
                    }
                ],
                "tw_core": [], "us_swing": [], "us_core": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (day_dir / "backcomputed_history.json").write_text(
        json.dumps({"1229.TW": {"code": "1229", "name": "聯華", "market": "TW", "records": recs}}, ensure_ascii=False),
        encoding="utf-8",
    )
    site_dir = tmp_path / "site"
    site_dir.mkdir()
    hist = json.loads(build_score_history(reports_root, site_dir).read_text(encoding="utf-8"))
    merged = hist["stocks"]["1229.TW"]["records"]
    assert len(merged) == 5
    # Real captured day must NOT be overwritten by backcomputed estimate
    assert merged[-1]["swing"] == 99.9
    assert not merged[-1].get("est")
    assert merged[0].get("est") is True


def test_expert_feeds_and_theme_modal_rendering(tmp_path: Path):
    from src.cloud.expert_feeds import (
        EXPERT_CONFIGS,
        build_expert_briefing_for_gemini,
        compute_freshness_window,
        parse_expert_rss_xml,
    )
    from src.report.renderer import render_all_reports

    start_dt, end_dt, _ = compute_freshness_window("2026-12-22")
    # 2026-12-22 is Tuesday -> window starts 2026-12-21 08:00 Taipei
    assert start_dt.strftime("%Y-%m-%d %H:%M") == "2026-12-21 08:00"

    mon_start, _, _ = compute_freshness_window("2026-12-21")
    # 2026-12-21 is Monday -> window reaches back to Friday 2026-12-18 08:00 Taipei
    assert mon_start.strftime("%Y-%m-%d %H:%M") == "2026-12-18 08:00"

    sample_sc_xml = """<rss version="2.0"><channel>
      <item>
        <title>2026/12/21(一)晶片禁令再升級 外資放假 台股集氣【早晨財經速解讀】</title>
        <link>https://soundcloud.com/example/ep1</link>
        <pubDate>Mon, 21 Dec 2026 01:09:05 +0000</pubDate>
        <description>開盤前30分鐘，08:30 - 09:00 讓我們一起解讀財經時事。參加財經皓角總經訂閱</description>
      </item>
      <item>
        <title>2026/12/18(五)舊集數不應入選</title>
        <link>https://soundcloud.com/example/ep0</link>
        <pubDate>Fri, 18 Dec 2026 01:11:00 +0000</pubDate>
        <description>舊集數</description>
      </item>
    </channel></rss>"""
    you_items = parse_expert_rss_xml(
        sample_sc_xml, "財經皓角 Podcast", EXPERT_CONFIGS["you_tinghao"], start_dt, end_dt
    )
    assert len(you_items) == 1
    assert "晶片禁令再升級" in you_items[0]["title"]
    assert you_items[0]["summary"] == ""  # Boilerplate stripped

    sample_gnews_xml = """<rss version="2.0"><channel>
      <item>
        <title>70萬粉絲財經YT游庭皓：系上最後一名的職涯故事 - 天下雜誌</title>
        <link>https://example.com/career</link>
        <pubDate>Mon, 21 Dec 2026 05:00:00 +0000</pubDate>
      </item>
      <item>
        <title>股市進場關鍵！李鎮宇看聯準會利率與AI供應鏈 - 財訊</title>
        <link>https://example.com/li-fresh</link>
        <pubDate>Mon, 21 Dec 2026 06:00:00 +0000</pubDate>
      </item>
    </channel></rss>"""
    # Lifestyle profile without market topic filtered out
    assert parse_expert_rss_xml(sample_gnews_xml, "新聞", EXPERT_CONFIGS["you_tinghao"], start_dt, end_dt) == []
    li_items = parse_expert_rss_xml(sample_gnews_xml, "新聞", EXPERT_CONFIGS["li_zhenyu"], start_dt, end_dt)
    assert len(li_items) == 1
    assert li_items[0]["source"] == "財訊"

    expert_obs = {
        "run_date": "2026-12-22",
        "window_label": "自 12/21 08:00 起",
        "experts": {
            "li_zhenyu": {
                "name": "李鎮宇", "role": "總經與利率估值", "icon": "🌐",
                "has_update": False, "summary": "", "items": [],
            },
            "you_tinghao": {
                "name": "游庭皓", "role": "景氣循環與盤勢", "icon": "🧭",
                "has_update": True, "summary": "晶片禁令升級下外資休假，觀察內資封關動向。",
                "items": [{"title": you_items[0]["title"], "source": "財經皓角 Podcast", "url": you_items[0]["url"], "published_at": you_items[0]["published_at"]}],
            },
        },
    }
    brief = build_expert_briefing_for_gemini(expert_obs)
    assert brief is not None and "游庭皓" in brief["body"] and "李鎮宇" not in brief["body"]

    report_data = {
        "run_date": "2026-12-22",
        "generated_at": "2026-12-22 08:30:00",
        "watchlist_source": "local_yaml",
        "gdrive_watchlist_url": "",
        "local_dashboard_path": str(tmp_path / "dashboard.html"),
        "email_top_n": 6,
        "stats": {"tw_scanned": 1, "us_scanned": 1},
        "macro": {
            "sources": [],
            "market_regime": {"rate_direction": "hawkish", "key_summary": "test"},
            "theme_adjustments": [
                {"theme": "defense_aerospace", "label": "國防軍工與航太", "direction": "tailwind", "score_delta": 8, "reason": "歐洲與台海國防預算升溫"}
            ],
            "upcoming_events": [],
            "news_references": [
                {"source": "BBC World", "title": "NATO defense spending rises amid tensions", "url": "https://example.com/nato", "pillar": "【國際地緣與美股】"}
            ],
            "expert_observations": expert_obs,
        },
        "executive_overview": "",
        "watchlist": [], "tw_swing": [], "tw_core": [], "us_swing": [], "us_core": [],
    }
    outs = render_all_reports(report_data, tmp_path)
    html = outs["dashboard"].read_text(encoding="utf-8")
    md = outs["markdown"].read_text(encoding="utf-8")
    assert "李鎮宇 ＆ 游庭皓 每日公開市場觀察" in html
    assert "今日有更新" in html
    assert "今日無更新" in html
    assert "https://soundcloud.com/example/ep1" in html
    assert "openThemeModal(0)" in html
    assert "themeModal" in html
    assert "https://example.com/nato" in html
    assert "今日無更新" in md

    # Verify per-theme TW & US stock recommendation builder (tailwind >=55 vs headwind resilience)
    import json
    from src.analysis.macro_schema import build_theme_stock_recommendations, load_sector_mapping
    from src.report.site_builder import build_score_history

    s_map = load_sector_mapping(Path("config/sector_mapping.yaml"))
    tw_eval = [
        {
            "ticker": "2634.TW", "code": "2634", "name": "漢翔", "market": "TW", "exchange": "TWSE",
            "swing_score": 72.5, "core_score": 68.0,
            "technical": {"close": 52.0, "change_1d_pct": 2.1},
            "scores": {"swing_tech": 74.0, "core_tech": 70.0, "chips": 68.0, "fundamental": 65.0, "macro_swing": 8.0, "macro_core": 6.8},
            "four_masters": {"swing_confidence_pct": 71.0, "core_confidence_pct": 66.0, "scores": {"buffett": 3.5, "livermore": 4.0, "li_zhenyu": 3.5, "you_tinghao": 2.5}},
            "macro": {"themes_swing": ["國防軍工與航太 (+8)"]},
        },
        {
            "ticker": "2208.TW", "code": "2208", "name": "台船", "market": "TW", "exchange": "TWSE",
            "swing_score": 48.0, "core_score": 45.0,
            "technical": {"close": 19.0, "change_1d_pct": -0.5},
            "scores": {"swing_tech": 45.0, "core_tech": 42.0, "chips": 50.0, "fundamental": 40.0, "macro_swing": 8.0, "macro_core": 6.8},
            "macro": {"themes_swing": ["國防軍工與航太 (+8)"]},
        },
    ]
    us_eval = [
        {
            "ticker": "LMT", "code": "LMT", "name": "Lockheed Martin", "market": "US",
            "swing_score": 66.0, "core_score": 74.0,
            "technical": {"close": 510.0, "change_1d_pct": 1.4},
            "scores": {"swing_tech": 65.0, "core_tech": 72.0, "chips": 60.0, "fundamental": 78.0, "macro_swing": 8.0, "macro_core": 6.8},
            "four_masters": {"swing_confidence_pct": 68.0, "core_confidence_pct": 74.0, "scores": {"buffett": 4.0, "livermore": 3.5, "li_zhenyu": 4.0, "you_tinghao": 3.0}},
            "macro": {"themes_swing": ["國防軍工與航太 (+8)"]},
        },
    ]
    recs = build_theme_stock_recommendations(
        macro_ctx=report_data["macro"],
        sector_mapping=s_map,
        tw_evaluated=tw_eval,
        us_evaluated=us_eval,
        selected_tickers={"LMT"},
    )
    def_rec = recs["defense_aerospace"]
    assert len(def_rec["tw"]) == 1 and def_rec["tw"][0]["code"] == "2634" and def_rec["tw"][0]["in_top_list"] is False
    assert def_rec["tw"][0]["four_masters"]["scores"]["buffett"] == 3.5
    assert len(def_rec["us"]) == 1 and def_rec["us"][0]["code"] == "LMT" and def_rec["us"][0]["in_top_list"] is True

    # Verify extra-attention theme pick (2634.TW) is ingested into score_history.json with 4 dimensions + 4 masters
    rep_root = tmp_path / "theme_hist_reports"
    d_dir = rep_root / "2026-12-22"
    d_dir.mkdir(parents=True)
    report_data["theme_recommendations"] = recs
    outs2 = render_all_reports(report_data, d_dir)
    html2 = outs2["dashboard"].read_text(encoding="utf-8")
    assert "['tw_picks', 'us_picks']" in html2
    assert "openTrendModal('" in html2

    site_out = tmp_path / "theme_hist_site"
    site_out.mkdir()
    hist_obj = json.loads(build_score_history(rep_root, site_out).read_text(encoding="utf-8"))
    assert "2634.TW" in hist_obj["stocks"]
    rec_2634 = hist_obj["stocks"]["2634.TW"]["records"][0]
    assert rec_2634["sw_tech"] == 74.0
    assert rec_2634["b"] == 3.5 and rec_2634["fm_sw"] == 71.0








