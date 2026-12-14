"""Gmail IMAP briefing reader and SMTP HTML report sender for cloud runners."""

from __future__ import annotations

import email
import imaplib
import logging
import smtplib
from datetime import datetime, timedelta
from email.header import decode_header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any

from bs4 import BeautifulSoup

logger = logging.getLogger("cloud.gmail")

BRIEFING_MARKERS = [
    "【每日晨報】",
    "【每日晚報】",
    "【科技夜報】",
]


def _decode_mime_header(raw_val: str | None) -> str:
    if not raw_val:
        return ""
    parts = decode_header(raw_val)
    decoded: list[str] = []
    for chunk, charset in parts:
        if isinstance(chunk, bytes):
            decoded.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            decoded.append(str(chunk))
    return "".join(decoded).strip()


def _extract_plain_text(msg: email.message.Message) -> str:
    html_body = ""
    text_body = ""
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition", "")).lower()
            if "attachment" in disp:
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if ctype == "text/html" and not html_body:
                html_body = decoded
            elif ctype == "text/plain" and not text_body:
                text_body = decoded
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if msg.get_content_type() == "text/html":
                html_body = decoded
            else:
                text_body = decoded

    if html_body:
        soup = BeautifulSoup(html_body, "lxml")
        for tag in soup(["script", "style"]):
            tag.decompose()
        return soup.get_text("\n", strip=True)
    return text_body.strip()


def fetch_recent_briefings_imap(
    gmail_address: str,
    app_password: str,
    lookback_days: int = 3,
    max_scan: int = 30,
) -> list[dict[str, str]]:
    """Fetch the newest copy of each of the 3 daily Gemini briefings from Gmail via IMAP."""
    if not gmail_address or not app_password:
        return []

    since_str = (datetime.now() - timedelta(days=lookback_days)).strftime("%d-%b-%Y")
    found: dict[str, dict[str, str]] = {}

    with imaplib.IMAP4_SSL("imap.gmail.com", 993) as imap:
        imap.login(gmail_address, app_password)
        imap.select("INBOX", readonly=True)

        status, data = imap.search(None, f'(SINCE "{since_str}" FROM "{gmail_address}")')
        if status != "OK" or not data or not data[0]:
            # Fallback: search all recent messages if sender alias differs
            status, data = imap.search(None, f'(SINCE "{since_str}")')
        if status != "OK" or not data or not data[0]:
            return []

        msg_ids = data[0].split()
        # Scan newest first until all 3 briefing types are found
        for mid in reversed(msg_ids[-max_scan:]):
            if len(found) == len(BRIEFING_MARKERS):
                break
            st, msg_data = imap.fetch(mid, "(RFC822)")
            if st != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                continue
            msg = email.message_from_bytes(msg_data[0][1])
            subject = _decode_mime_header(msg.get("Subject"))
            matched_marker = next((m for m in BRIEFING_MARKERS if m in subject), None)
            if not matched_marker or matched_marker in found:
                continue
            body_text = _extract_plain_text(msg)
            found[matched_marker] = {
                "marker": matched_marker,
                "subject": subject,
                "date": str(msg.get("Date", "")),
                "body": body_text[:12000],
            }

    ordered = [found[m] for m in BRIEFING_MARKERS if m in found]
    logger.info("IMAP fetched %d/3 daily briefings: %s", len(ordered), [b["subject"] for b in ordered])
    return ordered


def send_html_email_smtp(
    gmail_address: str,
    app_password: str,
    subject: str,
    html_body: str,
    to_address: str | None = None,
) -> bool:
    """Send an HTML email report via Gmail SMTP SSL."""
    if not gmail_address or not app_password:
        return False
    recipient = to_address or gmail_address
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = gmail_address
    msg["To"] = recipient
    msg.attach(MIMEText("請使用支援 HTML 的郵件檢視器查看今日台美股雙軌綜合選股日報。", "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
        smtp.login(gmail_address, app_password)
        smtp.sendmail(gmail_address, [recipient], msg.as_string())
    logger.info("Sent HTML email report to %s", recipient)
    return True
