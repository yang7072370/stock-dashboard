"""Python client for the private Google Apps Script Gmail & Watchlist bridge."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import requests

logger = logging.getLogger("cloud.gas_bridge")


def _parse_gas_json(resp: requests.Response) -> dict[str, Any]:
    resp.raise_for_status()
    try:
        data = resp.json()
    except Exception as exc:
        raise RuntimeError(
            f"Google Apps Script did not return JSON (check Web App 'Anyone' access setting): {resp.text[:240]}"
        ) from exc
    if not data.get("ok"):
        raise RuntimeError(f"GAS bridge rejected request: {data.get('error', data)}")
    return data


def fetch_briefings_via_gas(
    bridge_url: str, bridge_secret: str, timeout: int = 45
) -> list[dict[str, str]]:
    resp = requests.get(
        bridge_url.strip(),
        params={"key": bridge_secret.strip(), "action": "briefings"},
        timeout=timeout,
        allow_redirects=True,
    )
    data = _parse_gas_json(resp)
    briefings = data.get("briefings") or []
    logger.info("GAS bridge fetched %d/3 daily briefings", len(briefings))
    return briefings


def fetch_watchlist_csv_via_gas(
    bridge_url: str, bridge_secret: str, dest_csv: Path, timeout: int = 30
) -> bool:
    resp = requests.get(
        bridge_url.strip(),
        params={"key": bridge_secret.strip(), "action": "watchlist"},
        timeout=timeout,
        allow_redirects=True,
    )
    data = _parse_gas_json(resp)
    csv_text = str(data.get("csv", "")).strip()
    if not csv_text:
        return False
    dest_csv.parent.mkdir(parents=True, exist_ok=True)
    dest_csv.write_text(csv_text, encoding="utf-8")
    logger.info("GAS bridge synced private Google Sheet watchlist (%d bytes)", len(csv_text))
    return True


def send_email_via_gas(
    bridge_url: str,
    bridge_secret: str,
    subject: str,
    html_body: str,
    timeout: int = 45,
) -> bool:
    payload = {
        "key": bridge_secret.strip(),
        "action": "send_report",
        "subject": subject,
        "html_body": html_body,
    }
    resp = requests.post(
        bridge_url.strip(),
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "text/plain; charset=utf-8"},
        timeout=timeout,
        allow_redirects=True,
    )
    data = _parse_gas_json(resp)
    logger.info("GAS bridge sent HTML email report to %s", data.get("to", "owner"))
    return bool(data.get("sent", True))
