"""Standalone Daily Revenue Intelligence Brief entry point for GitHub Actions.

Mirrors the Mistral workflow (`apps/worker/src/worker/workflows/revenue_brief.py`)
using the shared core in `brief_core.py`: sources are fetched directly over
HTTP, drafted with a free-tier Google Gemini model, delivered via Gmail SMTP.

Required environment:
- GEMINI_API_KEY: Google AI Studio API key (free tier covers the 2 daily calls)
- GMAIL_APP_PASSWORD (or SMTP_PASSWORD): sending credential. Default mode is
  Gmail SMTP with an app password. To send via another relay (e.g. Brevo,
  which accepts logins from any IP) set SMTP_HOST/SMTP_PORT/SMTP_LOGIN
  and put its SMTP key in SMTP_PASSWORD.
Optional environment:
- GEMINI_MODEL: model override (default: gemini-2.5-flash, free-tier safe)
- BRIEF_RECIPIENT_EMAIL: destination address (default: the coded default)
- GMAIL_FROM_USER: sending address (default: the coded default)

Usage:
  python scripts/send_daily_brief.py [--dry-run] [--recipient someone@example.com]
      [--send-policy {always,auto}]

Send policy:
- always: send the brief every run (manual runs, and the Wednesday schedule).
- auto:   send on Wednesday, and on any other day only when at least one update
          scores 5/5 (sent as a [CRITICAL] alert); otherwise exit quietly.
"""

import argparse
import asyncio
import os
import sys
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "worker" / "src"))

from worker.workflows.brief_core import (  # noqa: E402
    DEFAULT_RECIPIENT_EMAIL,
    KIGALI_TZ,
    RECIPIENT_ENV,
    Brief,
    draft_brief,
    render_brief,
    research_findings,
    send_email_message,
)


def _required(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise SystemExit(f"Missing required environment variable: {name}")
    return value


async def _research(api_key: str, date: str) -> str:
    return await research_findings(api_key, date)


async def _draft(api_key: str, findings: str, date: str) -> Brief:
    return await draft_brief(api_key, findings, date)


FULL_BRIEF_WEEKDAY = 2  # Wednesday - full brief day (Kigali time)


def _is_full_brief_day(now: datetime) -> bool:
    return now.weekday() == FULL_BRIEF_WEEKDAY


def _send(recipient: str, sender: str, subject: str, body: str) -> None:
    message = EmailMessage()
    message["From"] = formataddr(("Revenue Intelligence Agent", sender))
    message["To"] = recipient
    message["Subject"] = subject
    escaped = body.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    message.set_content(body)
    message.add_alternative(
        '<html><body><pre style="font-family:Arial,sans-serif;font-size:13px;'
        'white-space:pre-wrap">'
        f"{escaped}"
        "</pre></body></html>",
        subtype="html",
    )
    send_email_message(message)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run", action="store_true", help="Print the brief without emailing"
    )
    parser.add_argument("--recipient", help="Override the destination email address")
    parser.add_argument(
        "--send-policy",
        choices=("always", "auto"),
        default="always",
        help=(
            "always: send every run (manual + Wednesday schedule). "
            "auto: send on Wednesday or when an update scores 5/5, else skip."
        ),
    )
    args = parser.parse_args()

    api_key = _required("GEMINI_API_KEY")
    recipient = (
        args.recipient or os.environ.get(RECIPIENT_ENV, "") or DEFAULT_RECIPIENT_EMAIL
    )
    sender = os.environ.get("GMAIL_FROM_USER", "") or DEFAULT_RECIPIENT_EMAIL

    now = datetime.now(KIGALI_TZ)
    date = now.strftime("%A %d %B %Y")

    findings = asyncio.run(_research(api_key, date))
    brief = asyncio.run(_draft(api_key, findings, date))
    rendered = render_brief(brief)
    print(rendered)

    if args.dry_run:
        print("\n[dry-run] email not sent", file=sys.stderr)
        return

    critical = [u for u in brief.updates if u.risk_score >= 5]
    full_day = _is_full_brief_day(now)
    if args.send_policy == "auto" and not full_day and not critical:
        print(
            "\n[alert-only] No update scored 5/5 today and it is not Wednesday "
            "- brief not sent.",
            file=sys.stderr,
        )
        return

    if not (os.environ.get("SMTP_PASSWORD") or os.environ.get("GMAIL_APP_PASSWORD")):
        raise SystemExit(
            "Missing required environment variable: SMTP_PASSWORD (or GMAIL_APP_PASSWORD)"
        )
    subject = f"Daily Revenue Intelligence Brief \u2013 {date}"
    if critical and not full_day:
        subject = f"[CRITICAL] {subject}"
    _send(recipient, sender, subject, rendered)
    print(f"\nSent to: {recipient}", file=sys.stderr)


if __name__ == "__main__":
    main()
