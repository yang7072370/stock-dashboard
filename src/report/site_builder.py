"""Build a deploy-ready static web site (`site/`) for mobile PWA access (Cloudflare / GitHub Pages)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path


MANIFEST_JSON = {
    "name": "AI 台美股雙軌選股日報",
    "short_name": "AI選股日報",
    "description": "結合 Gmail 每日三報與技術、籌碼、基本面雙軌分析的台美股互動選股儀表板",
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


def build_static_site(reports_root: Path, site_dir: Path) -> dict[str, Path | list[str]]:
    """Copy latest and historical dashboards into `site/` with Android PWA manifest."""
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

    return {"site_dir": site_dir, "index": latest_index, "dates": dates}
