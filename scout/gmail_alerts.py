"""Optional Gmail job-alert ingestion (LinkedIn & Indeed saved-search emails).

Safely parses job-alert emails without scraping behind login/anti-bot walls.
Supports two modes automatically:
1. Cloud / IMAP mode: set GMAIL_USER and GMAIL_APP_PASSWORD env vars (e.g. GitHub Actions secrets).
2. Local gogcli mode: uses local `gog gmail` CLI if installed and authenticated (and IMAP vars not set).

If neither is configured, returns an empty list gracefully.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import email
from email.header import decode_header
import hashlib
import imaplib
import json
import os
import re
import shutil
import subprocess
from typing import Any

from scout.models import Job
from scout.sources import strip_html

LINKEDIN_JOB_URL_RE = re.compile(r"https?://(?:www\.)?linkedin\.com/comm/jobs/view/(\d+)|https?://(?:www\.)?linkedin\.com/jobs/view/(\d+)", re.I)
INDEED_JOB_URL_RE = re.compile(r"https?://(?:jp\.)?indeed\.com/(?:rc/clk|viewjob)\?[^\s\"'<>]+", re.I)


def _decode_mime_header(value: str) -> str:
    parts = decode_header(value or "")
    out = []
    for text, enc in parts:
        if isinstance(text, bytes):
            out.append(text.decode(enc or "utf-8", errors="replace"))
        else:
            out.append(str(text))
    return "".join(out)


def parse_alert_email_body(sender: str, subject: str, body_html_or_text: str, received_date: str = "") -> list[Job]:
    """Extract normalized Job stubs from a LinkedIn or Indeed alert email body."""
    jobs: list[Job] = []
    sender_l = (sender or "").lower()
    seen_urls: set[str] = set()

    if "linkedin" in sender_l:
        # Find anchor tags pointing to LinkedIn job view links
        for m in re.finditer(r'<a[^>]+href="([^"]*linkedin\.com/(?:comm/)?jobs/view/(\d+)[^"]*)"[^>]*>(.*?)</a>', body_html_or_text, re.S | re.I):
            raw_url, job_id, anchor_html = m.groups()
            clean_url = f"https://www.linkedin.com/jobs/view/{job_id}/"
            if clean_url in seen_urls:
                continue
            title = re.sub(r"\s+", " ", strip_html(anchor_html)).strip()
            if len(title) < 4 or title.lower() in {"view job", "apply", "see all jobs", "apply with resume"}:
                continue
            seen_urls.add(clean_url)
            # Attempt to grab company name immediately following anchor
            tail = strip_html(body_html_or_text[m.end():m.end() + 400])
            tail_lines = [ln.strip() for ln in tail.splitlines() if ln.strip()]
            company = tail_lines[0].split("·")[0].strip() if tail_lines else "LinkedIn Alert"
            if len(company) > 80:
                company = "LinkedIn Alert"
            jobs.append(
                Job(
                    source="gmail_linkedin",
                    external_id=f"li:{job_id}",
                    company=company,
                    title=title,
                    url=clean_url,
                    location="Tokyo, Japan",
                    description=f"{title} at {company}. {tail[:500]}",
                    posted_at=received_date,
                )
            )
    elif "indeed" in sender_l:
        for m in re.finditer(r'<a[^>]+href="(https?://(?:jp\.)?indeed\.com/(?:rc/clk|viewjob)[^"]+)"[^>]*>(.*?)</a>', body_html_or_text, re.S | re.I):
            raw_url, anchor_html = m.groups()
            clean_url = raw_url.replace("&amp;", "&")
            if clean_url in seen_urls:
                continue
            title = re.sub(r"\s+", " ", strip_html(anchor_html)).strip()
            if len(title) < 4 or title.lower() in {"view job", "apply now", "see more jobs"}:
                continue
            seen_urls.add(clean_url)
            tail = strip_html(body_html_or_text[m.end():m.end() + 400])
            tail_lines = [ln.strip() for ln in tail.splitlines() if ln.strip()]
            company = tail_lines[0].split("-")[0].strip() if tail_lines else "Indeed Alert"
            if len(company) > 80:
                company = "Indeed Alert"
            ext_id = "indeed:" + hashlib.sha256(clean_url.encode("utf-8")).hexdigest()[:12]
            jobs.append(
                Job(
                    source="gmail_indeed",
                    external_id=ext_id,
                    company=company,
                    title=title,
                    url=clean_url,
                    location="Tokyo, Japan",
                    description=f"{title} at {company}. {tail[:500]}",
                    posted_at=received_date,
                )
            )
    return jobs


def _fetch_via_imap(user: str, app_password: str, lookback_days: int = 7) -> list[Job]:
    since_str = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime("%d-%b-%Y")
    jobs: list[Job] = []
    mail = imaplib.IMAP4_SSL("imap.gmail.com", 993)
    try:
        mail.login(user, app_password)
        mail.select("INBOX", readonly=True)
        queries = [
            f'(SINCE "{since_str}" FROM "jobalerts-noreply@linkedin.com")',
            f'(SINCE "{since_str}" FROM "alert@indeed.com")',
        ]
        msg_ids: set[bytes] = set()
        for q in queries:
            typ, data = mail.search(None, q)
            if typ == "OK" and data and data[0]:
                msg_ids.update(data[0].split())
        for mid in list(msg_ids)[:25]:
            typ, msg_data = mail.fetch(mid, "(RFC822)")
            if typ != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                continue
            msg = email.message_from_bytes(msg_data[0][1])
            sender = _decode_mime_header(msg.get("From", ""))
            subject = _decode_mime_header(msg.get("Subject", ""))
            date_hdr = (msg.get("Date", "") or "")[:16]
            html_body = ""
            text_body = ""
            if msg.is_multipart():
                for part in msg.walk():
                    ctype = part.get_content_type()
                    payload = part.get_payload(decode=True)
                    if not payload:
                        continue
                    decoded = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
                    if ctype == "text/html":
                        html_body += decoded
                    elif ctype == "text/plain":
                        text_body += decoded
            else:
                payload = msg.get_payload(decode=True)
                if payload:
                    html_body = payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
            jobs.extend(parse_alert_email_body(sender, subject, html_body or text_body, received_date=date_hdr))
    except Exception:
        return []
    finally:
        try:
            mail.logout()
        except Exception:
            pass
    return jobs


def _fetch_via_gog(lookback_days: int = 7) -> list[Job]:
    if not shutil.which("gog"):
        return []
    query = f"from:(jobalerts-noreply@linkedin.com OR alert@indeed.com) newer_than:{lookback_days}d"
    try:
        res = subprocess.run(
            ["gog", "gmail", "search", query, "--max", "15", "--json"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return []
        threads = json.loads(res.stdout)
        if not isinstance(threads, list):
            threads = threads.get("threads", []) if isinstance(threads, dict) else []
    except Exception:
        return []

    jobs: list[Job] = []
    for th in threads[:15]:
        tid = th.get("id") or th.get("threadId")
        if not tid:
            continue
        try:
            msg_res = subprocess.run(
                ["gog", "gmail", "thread", "get", str(tid), "--json"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if msg_res.returncode != 0 or not msg_res.stdout.strip():
                continue
            tdata = json.loads(msg_res.stdout)
            for m in tdata.get("messages", []):
                sender = m.get("from", "")
                subject = m.get("subject", "")
                body = m.get("bodyHtml") or m.get("body") or m.get("snippet") or ""
                jobs.extend(parse_alert_email_body(sender, subject, body))
        except Exception:
            continue
    return jobs


def fetch_gmail_alerts(cfg: dict[str, Any]) -> list[Job]:
    if not cfg.get("enabled", True):
        return []
    lookback = int(cfg.get("lookback_days", 7))
    gmail_user = os.environ.get("GMAIL_USER", "").strip()
    gmail_pass = os.environ.get("GMAIL_APP_PASSWORD", "").strip()
    if gmail_user and gmail_pass:
        return _fetch_via_imap(gmail_user, gmail_pass, lookback_days=lookback)
    return _fetch_via_gog(lookback_days=lookback)
