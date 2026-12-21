"""Build a deploy-ready static web site (`site/`) and accumulated `score_history.json`."""

from __future__ import annotations

import json
import logging
import re
import shutil
from pathlib import Path
from typing import Any

logger = logging.getLogger("report.site_builder")

MANIFEST_JSON = {
    "name": "AI 台美股雙軌選股日報",
    "short_name": "AI選股日報",
    "description": "結合新聞宏觀與技術、籌碼、基本面及四專家心法的台美股互動選股儀表板",
    "start_url": "./",
    "display": "standalone",
    "background_color": "#0b1120",
    "theme_color": "#0b1120",
    "icons": [
        {
            "src": "icon.svg",
            "sizes": "any",
            "type": "image/svg+xml",
            "purpose": "any maskable",
        }
    ],
}

ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
  <rect width="512" height="512" rx="112" fill="#0b1120"/>
  <rect x="24" y="24" width="464" height="464" rx="92" fill="#111827" stroke="#38bdf8" stroke-width="12"/>
  <polyline points="96,344 188,258 258,302 356,174 416,204" fill="none" stroke="#38bdf8" stroke-width="26" stroke-linecap="round" stroke-linejoin="round"/>
  <circle cx="356" cy="174" r="18" fill="#4ade80"/>
  <circle cx="416" cy="204" r="16" fill="#38bdf8"/>
  <text x="256" y="432" text-anchor="middle" font-family="sans-serif" font-size="64" font-weight="700" fill="#f1f5f9">AI 選股</text>
</svg>
"""

_REPORT_DATA_RE = re.compile(r"const\s+REPORT_DATA\s*=\s*(\{.*?\});\s*\n", re.DOTALL)


def collect_available_dates(reports_root: Path) -> list[str]:
    """Return sorted descending list of YYYY-MM-DD report folders that contain dashboard.html."""
    if not reports_root.exists():
        return []
    dates = [
        p.name
        for p in reports_root.iterdir()
        if p.is_dir() and len(p.name) == 10 and (p / "dashboard.html").exists()
    ]
    return sorted(dates, reverse=True)


def _extract_report_data_from_html(html_path: Path) -> dict[str, Any] | None:
    """Backfill embedded REPORT_DATA JSON from an archived dashboard HTML file using JSON raw_decode."""
    if not html_path.exists():
        return None
    try:
        text = html_path.read_text(encoding="utf-8", errors="ignore")
        marker = "const REPORT_DATA ="
        pos = text.find(marker)
        if pos == -1:
            return None
        start = text.find("{", pos + len(marker))
        if start == -1:
            return None
        obj, _ = json.JSONDecoder().raw_decode(text, start)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _snapshot_from_stock(run_date: str, s: dict[str, Any]) -> dict[str, Any]:
    sc = s.get("scores") or {}
    tech = s.get("technical") or {}
    fm = s.get("four_masters") or {}
    fm_sc = fm.get("scores") or {}
    rec: dict[str, Any] = {
        "d": run_date,
        "close": tech.get("close"),
        "swing": s.get("swing_score"),
        "core": s.get("core_score"),
        "sw_tech": sc.get("swing_tech"),
        "co_tech": sc.get("core_tech"),
        "chips": sc.get("chips"),
        "fund": sc.get("fundamental"),
        "mac_sw": sc.get("macro_swing"),
        "mac_co": sc.get("macro_core"),
    }
    if fm_sc:
        rec["fm_sw"] = fm.get("swing_confidence_pct")
        rec["fm_co"] = fm.get("core_confidence_pct")
        rec["b"] = fm_sc.get("buffett")
        rec["l"] = fm_sc.get("livermore")
        rec["z"] = fm_sc.get("li_zhenyu")
        rec["y"] = fm_sc.get("you_tinghao")
    return rec


def _ingest_report_data_into_history(
    stocks_map: dict[str, dict[str, Any]], report_data: dict[str, Any]
) -> None:
    from src.analysis.four_masters import evaluate_four_masters

    run_date = str(report_data.get("run_date") or "").strip()
    if len(run_date) != 10:
        return
    macro_ind = report_data.get("macro_indicators")
    def _upsert_stock_snap(s: dict[str, Any], allow_overwrite_full: bool = True) -> None:
        ticker = str(s.get("ticker") or "").strip()
        if not ticker:
            return
        # Backfill four_masters for ranks #11-#12 on archived days that had macro_indicators
        if not s.get("four_masters") and macro_ind and s.get("technical") and s.get("scores"):
            s = {**s, "four_masters": evaluate_four_masters(s, macro_ind)}
        entry = stocks_map.setdefault(
            ticker,
            {
                "code": s.get("code", ticker.split(".")[0]),
                "name": s.get("name", ticker),
                "market": s.get("market", "US"),
                "by_date": {},
            },
        )
        if s.get("name"):
            entry["name"] = s["name"]
        snap = _snapshot_from_stock(run_date, s)
        prev = entry["by_date"].get(run_date)
        if prev is None:
            entry["by_date"][run_date] = snap
            return
        if not allow_overwrite_full:
            # Fill only missing fields without clobbering a full snapshot from primary buckets
            merged = dict(prev)
            for k, v in snap.items():
                if v is not None and merged.get(k) is None:
                    merged[k] = v
            entry["by_date"][run_date] = merged
            return
        if "b" in prev and "b" not in snap:
            snap.update({k: prev[k] for k in ("fm_sw", "fm_co", "b", "l", "z", "y") if k in prev})
        entry["by_date"][run_date] = snap

    for bucket in ("watchlist", "tw_swing", "tw_core", "us_swing", "us_core"):
        for s in report_data.get(bucket) or []:
            _upsert_stock_snap(s, allow_overwrite_full=True)

    # Also ingest per-theme recommended TW/US stocks (including extra-attention picks outside Top 12)
    theme_recs = report_data.get("theme_recommendations") or {}
    for rec_info in theme_recs.values():
        if not isinstance(rec_info, dict):
            continue
        for mk in ("tw", "us"):
            for p in rec_info.get(mk) or []:
                if isinstance(p, dict) and p.get("ticker") and (p.get("scores") or p.get("four_masters")):
                    _upsert_stock_snap(p, allow_overwrite_full=False)


def build_score_history(
    reports_root: Path,
    site_dir: Path,
    existing_site_dir: Path | None = None,
    max_days: int = 60,
) -> Path:
    """Build & persist `site/score_history.json`, preserving prior history & backfilling archived HTMLs."""
    stocks_map: dict[str, dict[str, Any]] = {}

    # 1. Load previously accumulated score_history.json if available
    for candidate in filter(None, [existing_site_dir / "score_history.json" if existing_site_dir else None, site_dir / "score_history.json"]):
        if candidate.exists():
            try:
                old = json.loads(candidate.read_text(encoding="utf-8"))
                for ticker, info in (old.get("stocks") or {}).items():
                    by_d = {r["d"]: r for r in (info.get("records") or []) if r.get("d")}
                    stocks_map[ticker] = {
                        "code": info.get("code", ticker.split(".")[0]),
                        "name": info.get("name", ticker),
                        "market": info.get("market", "US"),
                        "by_date": by_d,
                    }
                break
            except Exception as exc:
                logger.warning("Could not read prior score_history.json: %s", exc)

    # 2. Backfill from archived HTMLs in existing_site_dir and reports_root (oldest -> newest)
    dated_sources: dict[str, Path] = {}
    if existing_site_dir and existing_site_dir.exists():
        for p in existing_site_dir.iterdir():
            if p.is_dir() and len(p.name) == 10 and (p / "index.html").exists():
                dated_sources[p.name] = p / "index.html"
    if reports_root.exists():
        for p in reports_root.iterdir():
            if p.is_dir() and len(p.name) == 10:
                if (p / "selection_data.json").exists():
                    dated_sources[p.name] = p / "selection_data.json"
                elif (p / "dashboard.html").exists():
                    dated_sources[p.name] = p / "dashboard.html"

    for d in sorted(dated_sources.keys()):
        src = dated_sources[d]
        payload = None
        if src.suffix == ".json":
            try:
                payload = json.loads(src.read_text(encoding="utf-8"))
            except Exception:
                payload = None
        else:
            payload = _extract_report_data_from_html(src)
        if payload:
            _ingest_report_data_into_history(stocks_map, payload)

    # 2b. Merge backcomputed prior-day history ONLY for missing dates (never overwriting real daily captures!)
    if reports_root.exists():
        for p in sorted(reports_root.iterdir()):
            bc_file = p / "backcomputed_history.json"
            if p.is_dir() and len(p.name) == 10 and bc_file.exists():
                try:
                    bc_map = json.loads(bc_file.read_text(encoding="utf-8"))
                    for ticker, info in bc_map.items():
                        entry = stocks_map.setdefault(
                            ticker,
                            {
                                "code": info.get("code", ticker.split(".")[0]),
                                "name": info.get("name", ticker),
                                "market": info.get("market", "US"),
                                "by_date": {},
                            },
                        )
                        for rec in info.get("records") or []:
                            d_key = rec.get("d")
                            if not d_key:
                                continue
                            # Strictly keep existing real snapshot; only fill genuinely missing prior days
                            if d_key not in entry["by_date"]:
                                entry["by_date"][d_key] = rec
                except Exception as exc:
                    logger.warning("Could not merge backcomputed_history.json from %s: %s", p.name, exc)

    # 3. Serialize compactly (trimmed to last `max_days` dates per stock)
    out_stocks: dict[str, Any] = {}
    all_dates: set[str] = set()
    for ticker, info in sorted(stocks_map.items()):
        recs = [info["by_date"][d] for d in sorted(info["by_date"].keys())[-max_days:]]
        if not recs:
            continue
        for r in recs:
            all_dates.add(r["d"])
        out_stocks[ticker] = {
            "code": info["code"],
            "name": info["name"],
            "market": info["market"],
            "records": recs,
        }

    history_payload = {
        "dates": sorted(all_dates),
        "stock_count": len(out_stocks),
        "stocks": out_stocks,
    }
    out_path = site_dir / "score_history.json"
    out_path.write_text(json.dumps(history_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    logger.info("score_history.json built: %d stocks across %d dates", len(out_stocks), len(all_dates))
    return out_path


def build_static_site(
    reports_root: Path,
    site_dir: Path,
    existing_site_dir: Path | None = None,
) -> dict[str, Path | list[str]]:
    """Copy latest and historical dashboards into `site/` with Android PWA manifest & score history."""
    site_dir.mkdir(parents=True, exist_ok=True)
    dates = collect_available_dates(reports_root)

    (site_dir / "manifest.json").write_text(
        json.dumps(MANIFEST_JSON, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (site_dir / "icon.svg").write_text(ICON_SVG, encoding="utf-8")
    (site_dir / "dates.json").write_text(
        json.dumps({"dates": dates, "latest": dates[0] if dates else ""}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    for d in dates:
        src_html = reports_root / d / "dashboard.html"
        dst_dir = site_dir / d
        dst_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_html, dst_dir / "index.html")

    latest_index = site_dir / "index.html"
    if dates:
        shutil.copy2(reports_root / dates[0] / "dashboard.html", latest_index)

    history_path = build_score_history(reports_root, site_dir, existing_site_dir=existing_site_dir)

    return {"site_dir": site_dir, "index": latest_index, "dates": dates, "score_history": history_path}
