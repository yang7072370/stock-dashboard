"""Unit tests for cloud Gmail IMAP/SMTP, Gemini analyst, and historical site preservation."""

from __future__ import annotations

import email
from email.header import Header
from email.mime.text import MIMEText
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.cloud.gemini_analyst import extract_macro_context_with_gemini, generate_commentary_with_gemini
from src.cloud.gmail_imap_smtp import _decode_mime_header, _extract_plain_text
from src.cloud.run_cloud_daily import _restore_historical_site_dates


def test_mime_decode_and_html_strip():
    encoded = str(Header("【每日晨報】國際衝突與美股市場深度分析簡報", "utf-8"))
    assert "【每日晨報】" in _decode_mime_header(encoded)

    msg = MIMEText("<h2>焦點新聞</h2><p>台積電進駐龍科三期</p><script>bad()</script>", "html", "utf-8")
    plain = _extract_plain_text(msg)
    assert "焦點新聞" in plain
    assert "台積電進駐龍科三期" in plain
    assert "bad()" not in plain


def test_restore_historical_site_dates(tmp_path: Path):
    existing = tmp_path / "existing_site"
    (existing / "2026-12-14").mkdir(parents=True)
    (existing / "2026-12-14" / "index.html").write_text("<html>old</html>", encoding="utf-8")

    reports = tmp_path / "reports"
    restored = _restore_historical_site_dates(existing, reports)
    assert restored == 1
    assert (reports / "2026-12-14" / "dashboard.html").read_text(encoding="utf-8") == "<html>old</html>"


def test_gemini_extract_and_commentary_mocked():
    fake_macro = {
        "date": "2026-12-15",
        "sources": ["【每日晨報】"],
        "market_regime": {"us_stance": "neutral", "tw_stance": "neutral", "rate_direction": "hawkish", "key_summary": "測試"},
        "theme_adjustments": [{"theme": "cybersecurity", "label": "資安", "direction": "tailwind", "score_delta": 8, "reason": "測試"}],
        "explicit_tickers": [],
        "upcoming_events": ["PPI"],
    }
    fake_comm = {
        "executive_overview": "今日市場中性偏審慎",
        "stock_commentaries": {"2330.TW": "【龍頭穩健】基本面強勁"},
    }

    with patch("src.cloud.gemini_analyst._call_gemini_json", side_effect=[fake_macro, fake_comm]):
        m = extract_macro_context_with_gemini(
            "fake-key",
            [{"subject": "【每日晨報】", "date": "2026-12-15", "body": "內容"}],
            {"cybersecurity": {"label": "資安"}},
            "2026-12-15",
        )
        assert m["market_regime"]["rate_direction"] == "hawkish"

        c = generate_commentary_with_gemini(
            "fake-key",
            {
                "run_date": "2026-12-15",
                "macro": m,
                "watchlist": [
                    {
                        "ticker": "2330.TW",
                        "name": "台積電",
                        "market": "TW",
                        "sector": "半導體業",
                        "is_watchlist": True,
                        "technical": {"close": 2050, "change_1d_pct": 1.5, "support": 1960, "resistance": 2200, "rsi14": 55},
                        "swing_score": 60,
                        "core_score": 82,
                        "scores": {"swing_tech": 55, "core_tech": 70, "chips": 60, "fundamental": 95, "macro_swing": 6, "macro_core": 5},
                        "auto_summary": "基本面強",
                        "risk_flags": [],
                    }
                ],
                "tw_swing": [],
                "tw_core": [],
                "us_swing": [],
                "us_core": [],
            },
        )
        assert "2330.TW" in c["stock_commentaries"]


def test_gas_bridge_client_mocked(tmp_path: Path):
    from src.cloud.gas_bridge import (
        fetch_briefings_via_gas,
        fetch_watchlist_csv_via_gas,
        send_email_via_gas,
    )

    resp_brief = MagicMock()
    resp_brief.json.return_value = {"ok": True, "briefings": [{"subject": "【每日晨報】", "date": "2026-12-15", "body": "內容"}]}
    resp_wl = MagicMock()
    resp_wl.json.return_value = {"ok": True, "csv": "market,ticker,name,action,note\nTW,2330,台積電,watch,核心"}
    resp_mail = MagicMock()
    resp_mail.json.return_value = {"ok": True, "sent": True, "to": "test@example.com"}

    with patch("src.cloud.gas_bridge.requests.get", side_effect=[resp_brief, resp_wl]), patch(
        "src.cloud.gas_bridge.requests.post", return_value=resp_mail
    ):
        b = fetch_briefings_via_gas("https://script.google.com/macros/s/test/exec", "sec123")
        assert len(b) == 1
        dest = tmp_path / "wl.csv"
        assert fetch_watchlist_csv_via_gas("https://script.google.com/macros/s/test/exec", "sec123", dest) is True
        assert "2330" in dest.read_text(encoding="utf-8")
        assert send_email_via_gas("https://script.google.com/macros/s/test/exec", "sec123", "Sub", "<b>Hi</b>") is True


def test_gemini_search_grounding_mocked():
    from src.cloud.gemini_analyst import research_daily_briefings_with_search

    with patch(
        "src.cloud.gemini_analyst._call_gemini_text_with_search",
        return_value=("【一、美股與地緣政治】重點摘要...", ["Reuters", "中央社"]),
    ):
        briefings = research_daily_briefings_with_search("fake-key", "2026-12-15")
        assert len(briefings) == 1
        assert "Reuters" in briefings[0]["subject"]
        assert "美股與地緣政治" in briefings[0]["body"]


def test_rss_xml_parser():
    from src.cloud.news_rss import _parse_rss_xml

    sample = """<rss><channel>
      <item><title>Fed signals hawkish hold</title><description>&lt;p&gt;Treasury yields rise.&lt;/p&gt;</description><pubDate>Mon, 14 Dec 2026</pubDate></item>
    </channel></rss>"""
    items = _parse_rss_xml(sample, "CNBC", limit=5)
    assert len(items) == 1
    assert items[0]["source"] == "CNBC"
    assert items[0]["title"] == "Fed signals hawkish hold"
    assert items[0]["summary"] == "Treasury yields rise."


def test_ntfy_notification_builder_and_sender():
    import json
    from src.cloud.notify import build_notification_content, send_ntfy_notification

    sample_data = {
        "run_date": "2026-12-15",
        "mobile_dashboard_url": "https://yang7072370.github.io/stock-dashboard/",
        "gdrive_watchlist_url": "https://github.com/yang7072370/stock-dashboard/edit/main/config/watchlist.yaml",
        "macro": {"market_regime": {"key_summary": "聯準會偏鷹、資安與軍工順風"}},
        "watchlist": [{"code": "2330", "name": "台積電", "swing_score": 45.0, "core_score": 81.0}],
        "tw_swing": [{"code": "6214", "name": "精誠", "swing_score": 90.2}],
        "tw_core": [{"code": "2480", "name": "敦陽科", "core_score": 98.5}],
        "us_swing": [{"code": "HWM", "name": "Howmet", "swing_score": 89.1}],
        "us_core": [{"code": "META", "name": "Meta", "core_score": 91.7}],
    }
    content = build_notification_content(sample_data)
    assert "2026-12-15" in content["title"]
    assert "台積電" in content["message"]
    assert "6214" in content["message"]

    fake_resp = MagicMock()
    with patch("src.cloud.notify.requests.post", return_value=fake_resp) as mock_post:
        ok = send_ntfy_notification(
            topic="my-secret-topic",
            title=content["title"],
            message=content["message"],
            click_url=content["dashboard_url"],
            watchlist_url=content["watchlist_url"],
        )
        assert ok is True
        sent_body = json.loads(mock_post.call_args.kwargs["data"].decode("utf-8"))
        assert sent_body["topic"] == "my-secret-topic"
        assert sent_body["click"] == "https://yang7072370.github.io/stock-dashboard/"
        assert len(sent_body["actions"]) == 2




