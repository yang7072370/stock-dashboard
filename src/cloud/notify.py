"""Android push notifications (ntfy.sh & optional Telegram) after daily dashboard deployment."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import requests

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("cloud.notify")

ROOT_DIR = Path(__file__).resolve().parent.parent.parent


def find_latest_selection_json(reports_root: Path) -> Path | None:
    if not reports_root.exists():
        return None
    dated = sorted(
        [
            p / "selection_data.json"
            for p in reports_root.iterdir()
            if p.is_dir() and len(p.name) == 10 and (p / "selection_data.json").exists()
        ],
        reverse=True,
    )
    return dated[0] if dated else None


def build_notification_content(data: dict[str, Any]) -> dict[str, Any]:
    """Build crisp Traditional Chinese notification title, body, and click URLs."""
    run_date = data.get("run_date", "")
    dashboard_url = data.get("mobile_dashboard_url") or "https://yang7072370.github.io/stock-dashboard/"
    watchlist_url = data.get("gdrive_watchlist_url") or "https://github.com/yang7072370/stock-dashboard/edit/main/config/watchlist.yaml"

    wl_parts: list[str] = []
    for s in (data.get("watchlist") or [])[:5]:
        label = s.get("name", s.get("code", ""))[:6]
        wl_parts.append(f"{label}(短{s.get('swing_score', 0):.0f}/核{s.get('core_score', 0):.0f})")

    def _top_pick(bucket: str, score_key: str) -> str:
        items = data.get(bucket) or []
        if not items:
            return "無"
        top = items[0]
        return f"{top.get('code')} {top.get('name')} ({top.get(score_key, 0):.0f})"

    lines: list[str] = []
    if wl_parts:
        lines.append("⭐ 追蹤：" + "・".join(wl_parts))
    lines.append(f"🇹🇼 台股：波段 {_top_pick('tw_swing', 'swing_score')}｜核心 {_top_pick('tw_core', 'core_score')}")
    lines.append(f"🇺🇸 美股：波段 {_top_pick('us_swing', 'swing_score')}｜核心 {_top_pick('us_core', 'core_score')}")

    summary = ((data.get("macro") or {}).get("market_regime") or {}).get("key_summary", "")
    if summary:
        lines.append("🌍 " + summary[:72] + ("…" if len(summary) > 72 else ""))

    return {
        "title": f"📊 AI選股日報 ({run_date}) 已更新",
        "message": "\n".join(lines),
        "dashboard_url": dashboard_url,
        "watchlist_url": watchlist_url,
    }


def send_ntfy_notification(
    topic: str,
    title: str,
    message: str,
    click_url: str,
    watchlist_url: str = "",
    server: str = "https://ntfy.sh",
    token: str = "",
    timeout: int = 20,
) -> bool:
    """Publish a UTF-8 push notification to ntfy using its JSON API."""
    clean_topic = topic.strip().strip("/")
    if not clean_topic:
        return False

    actions: list[dict[str, Any]] = [
        {"action": "view", "label": "📲 開啟儀表板", "url": click_url, "clear": True}
    ]
    if watchlist_url:
        actions.append({"action": "view", "label": "📱 編輯追蹤名單", "url": watchlist_url})

    payload = {
        "topic": clean_topic,
        "title": title,
        "message": message,
        "priority": 3,
        "tags": ["chart_with_upwards_trend"],
        "click": click_url,
        "actions": actions,
    }
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token.strip():
        headers["Authorization"] = f"Bearer {token.strip()}"

    url = server.rstrip("/") + "/"
    resp = requests.post(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=headers, timeout=timeout)
    resp.raise_for_status()
    logger.info("Sent Android ntfy push notification to topic '%s'", clean_topic[:6] + "***")
    return True


def send_telegram_notification(
    bot_token: str,
    chat_id: str,
    title: str,
    message: str,
    click_url: str,
    timeout: int = 20,
) -> bool:
    if not bot_token.strip() or not chat_id.strip():
        return False
    url = f"https://api.telegram.org/bot{bot_token.strip()}/sendMessage"
    text = f"<b>{title}</b>\n\n{message}\n\n📲 <a href=\"{click_url}\">點此開啟手機互動儀表板</a>"
    resp = requests.post(
        url,
        json={"chat_id": chat_id.strip(), "text": text, "parse_mode": "HTML", "disable_web_page_preview": True},
        timeout=timeout,
    )
    resp.raise_for_status()
    logger.info("Sent Telegram push notification")
    return True


def main() -> None:
    ntfy_topic = os.environ.get("NTFY_TOPIC", "").strip()
    ntfy_server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").strip() or "https://ntfy.sh"
    ntfy_token = os.environ.get("NTFY_TOKEN", "").strip()
    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    delay_sec = int(os.environ.get("NOTIFY_DELAY_SEC", "0") or "0")

    if not ntfy_topic and not (tg_token and tg_chat):
        logger.info("No push notification secrets configured (NTFY_TOPIC / TELEGRAM_*); skipping.")
        return

    if delay_sec > 0:
        logger.info("Waiting %ds for GitHub Pages CDN propagation before notifying...", delay_sec)
        time.sleep(delay_sec)

    sel_path = find_latest_selection_json(ROOT_DIR / "reports")
    if sel_path:
        data = json.loads(sel_path.read_text(encoding="utf-8"))
        content = build_notification_content(data)
    else:
        content = {
            "title": "📊 AI選股日報已更新",
            "message": "今日台美股雙軌綜合選股儀表板已完成雲端更新，點此立即查看！",
            "dashboard_url": "https://yang7072370.github.io/stock-dashboard/",
            "watchlist_url": "https://github.com/yang7072370/stock-dashboard/edit/main/config/watchlist.yaml",
        }

    if ntfy_topic:
        send_ntfy_notification(
            topic=ntfy_topic,
            title=content["title"],
            message=content["message"],
            click_url=content["dashboard_url"],
            watchlist_url=content["watchlist_url"],
            server=ntfy_server,
            token=ntfy_token,
        )
    if tg_token and tg_chat:
        send_telegram_notification(
            bot_token=tg_token,
            chat_id=tg_chat,
            title=content["title"],
            message=content["message"],
            click_url=content["dashboard_url"],
        )


if __name__ == "__main__":
    main()
