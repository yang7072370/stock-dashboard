"""Watchlist loader supporting local YAML and Google Drive exported CSV sync."""

from __future__ import annotations

import csv
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass
class WatchlistItem:
    market: str  # "TW" or "US"
    ticker: str  # Normalized Yahoo Finance ticker, e.g. "2330.TW" or "GOOGL"
    raw_code: str
    name: str
    note: str = ""
    action: str = "watch"  # "watch" or "exclude"


def normalize_ticker(
    market: str, raw_ticker: str, tw_exchange_map: dict[str, str] | None = None
) -> tuple[str, str]:
    """Normalize a user-entered ticker (e.g. '2330', '2330.TW', 'googl', 'BRK.B')."""
    m = market.strip().upper()
    raw = str(raw_ticker).strip().upper()
    if m == "TW":
        if raw.endswith(".TW") or raw.endswith(".TWO"):
            code = raw.split(".")[0]
            return raw, code
        code = raw
        if tw_exchange_map and code in tw_exchange_map:
            suffix = ".TWO" if tw_exchange_map[code] == "TPEX" else ".TW"
        else:
            suffix = ".TW"
        return f"{code}{suffix}", code
    # US market: Yahoo uses '-' instead of '.' for class shares like BRK-B
    normalized = raw.replace(".", "-")
    return normalized, normalized


def sync_gdrive_watchlist_csv(
    file_id: str, dest_csv: Path, timeout_sec: int = 30, retries: int = 2
) -> bool:
    """Export the cloud Google Sheet watchlist to CSV using `gdrive readonly export`."""
    import shutil
    import time

    if not file_id:
        return False
    gdrive_bin = shutil.which("gdrive")
    if not gdrive_bin:
        return False
    dest_csv.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(retries + 1):
        try:
            proc = subprocess.run(
                [gdrive_bin, "readonly", "export", file_id, str(dest_csv), "--format", "csv"],
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
            if proc.returncode == 0 and dest_csv.exists() and dest_csv.stat().st_size > 0:
                return True
        except Exception:
            pass
        if attempt < retries:
            time.sleep(2.0 * (attempt + 1))
    return False


def parse_watchlist_csv(
    csv_path: Path, tw_exchange_map: dict[str, str] | None = None
) -> tuple[list[WatchlistItem], set[str]]:
    """Parse a CSV exported from Google Sheets into watch items and excluded tickers."""
    watch_items: list[WatchlistItem] = []
    exclude_set: set[str] = set()
    if not csv_path.exists():
        return watch_items, exclude_set

    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if not row:
                continue
            # Normalize keys to lowercase/stripped
            norm = {
                (k or "").strip().lower(): (v or "").strip()
                for k, v in row.items()
            }
            market = norm.get("market", "").upper()
            raw_ticker = norm.get("ticker", "") or norm.get("code", "")
            if not raw_ticker:
                continue
            if market not in ("TW", "US"):
                market = "TW" if raw_ticker[0].isdigit() else "US"
            action = (norm.get("action", "watch") or "watch").lower()
            name = norm.get("name", "") or raw_ticker
            note = norm.get("note", "")
            ticker, code = normalize_ticker(market, raw_ticker, tw_exchange_map)
            if action in ("exclude", "ignore", "blacklist", "排除"):
                exclude_set.add(ticker)
            else:
                watch_items.append(
                    WatchlistItem(
                        market=market,
                        ticker=ticker,
                        raw_code=code,
                        name=name,
                        note=note,
                        action="watch",
                    )
                )
    return watch_items, exclude_set


def load_watchlist(
    local_yaml_path: Path,
    remote_csv_path: Path | None = None,
    gdrive_file_id: str = "",
    tw_exchange_map: dict[str, str] | None = None,
    attempt_sync: bool = True,
) -> dict[str, Any]:
    """Load and merge remote Google Drive watchlist (if available) with local YAML fallback."""
    synced = False
    if attempt_sync and gdrive_file_id and remote_csv_path is not None:
        synced = sync_gdrive_watchlist_csv(gdrive_file_id, remote_csv_path)

    watch_map: dict[str, WatchlistItem] = {}
    exclude_set: set[str] = set()

    # Load local YAML first
    if local_yaml_path.exists():
        data = yaml.safe_load(local_yaml_path.read_text(encoding="utf-8")) or {}
        for entry in data.get("watch", []) or []:
            market = str(entry.get("market", "US")).upper()
            raw_ticker = str(entry.get("ticker", "")).strip()
            if not raw_ticker:
                continue
            ticker, code = normalize_ticker(market, raw_ticker, tw_exchange_map)
            watch_map[ticker] = WatchlistItem(
                market=market,
                ticker=ticker,
                raw_code=code,
                name=str(entry.get("name", raw_ticker)),
                note=str(entry.get("note", "")),
                action="watch",
            )
        for entry in data.get("exclude", []) or []:
            if isinstance(entry, dict):
                market = str(entry.get("market", "US")).upper()
                raw_ticker = str(entry.get("ticker", "")).strip()
            else:
                raw_ticker = str(entry).strip()
                market = "TW" if raw_ticker[:1].isdigit() else "US"
            if raw_ticker:
                ticker, _ = normalize_ticker(market, raw_ticker, tw_exchange_map)
                exclude_set.add(ticker)

    # If remote CSV exists (newly synced or previously cached), remote overrides local watch list
    source = "local_yaml"
    if remote_csv_path is not None and remote_csv_path.exists():
        r_watch, r_exclude = parse_watchlist_csv(remote_csv_path, tw_exchange_map)
        if r_watch or r_exclude:
            watch_map = {item.ticker: item for item in r_watch}
            exclude_set |= r_exclude
            source = "gdrive_sheet_live" if synced else "gdrive_sheet_cached"

    # Remove excluded items from watch list if both listed
    for ex in exclude_set:
        watch_map.pop(ex, None)

    return {
        "source": source,
        "synced_live": synced,
        "watch": list(watch_map.values()),
        "exclude": exclude_set,
    }
