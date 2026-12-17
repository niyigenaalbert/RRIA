"""Shared core of the Daily Revenue Intelligence Brief.

Pure logic and constants only (no SDK imports) so the GitHub Actions entry
point can reuse this module as well as the Mistral workflow.

Research strategy (no paid provider needed): institutional sites and local
press are fetched directly over HTTP, and a free-tier Google Gemini model
summarizes/drafts via `generateContent` — no Mistral subscription required.
"""

from __future__ import annotations

import os
import sys
from datetime import timedelta, timezone
from email.message import EmailMessage
from html.parser import HTMLParser
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

KIGALI_TZ = timezone(timedelta(hours=2))

DEFAULT_RECIPIENT_EMAIL = "nigalbrt@gmail.com"
RECIPIENT_ENV = "BRIEF_RECIPIENT_EMAIL"
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465


def smtp_settings() -> tuple[str, int, bool]:
    """(host, port, use_ssl) — env overrides enable providers such as Brevo."""
    host = os.environ.get("SMTP_HOST", "").strip() or SMTP_HOST
    port = int(os.environ.get("SMTP_PORT", "").strip() or SMTP_PORT)
    return host, port, port == 465


def send_email_message(message: EmailMessage) -> None:
    """Deliver an EmailMessage via the configured SMTP relay.

    Defaults to Gmail (SMTP_SSL with an app password). To use another
    provider — e.g. Brevo, which accepts server-to-server logins from any IP:
      SMTP_HOST=smtp-relay.brevo.com  SMTP_PORT=587
      SMTP_LOGIN=<brevo login email>  SMTP_PASSWORD=<brevo SMTP key>
    """
    import smtplib
    from email.utils import parseaddr

    host, port, use_ssl = smtp_settings()
    login = (
        os.environ.get("SMTP_LOGIN", "").strip() or parseaddr(str(message["From"]))[1]
    )
    password = os.environ.get("SMTP_PASSWORD", "") or os.environ.get(
        "GMAIL_APP_PASSWORD", ""
    )
    if not password:
        raise RuntimeError("smtp_password_not_configured")
    try:
        if use_ssl:
            with smtplib.SMTP_SSL(host, port, timeout=30) as server:
                server.login(login, password)
                server.send_message(message)
        else:
            with smtplib.SMTP(host, port, timeout=30) as server:
                server.starttls()
                server.login(login, password)
                server.send_message(message)
    except smtplib.SMTPAuthenticationError as error:
        detail = str(error)
        print(
            f"SMTP authentication failed for login {login!r} against {host}:{port}: "
            f"{detail}",
            file=sys.stderr,
        )
        if "Unauthorized IP" in detail:
            print(
                "The relay rejected this IP address. For Brevo: SMTP key IP blocking "
                "is enabled. Go to Settings > Security > Authorized IPs and click "
                "'Deactivate blocking' for SMTP keys (server IPs such as GitHub "
                "Actions runners change on every run, so they cannot be listed).",
                file=sys.stderr,
            )
        else:
            print(
                "Check SMTP_LOGIN and SMTP_PASSWORD. For Brevo: SMTP_LOGIN is the "
                "login email shown on the SMTP & API page (often the account email, "
                "not the sender), SMTP_PASSWORD is its SMTP key copied in full, and "
                "the sender address must be verified first.",
                file=sys.stderr,
            )
        raise


# gemini-3.5-flash-lite sits in Google AI Studio's generous free tier (a plain API
# key, no billing); override with the GEMINI_MODEL environment variable.
RESEARCH_MODEL = "gemini-3.5-flash-lite"

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

# Free-tier models tried in order; Google returns 503 "high demand" spikes on
# the busy ones, so the chain falls through to quieter siblings.
FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-3.8-flash",
    "gemini-3.5-flash-lite",
    # Live free-tier model; Google's recommended replacement for 2.0-flash.
    # Note: retires 2027-01-28 on Vertex AI - revisit the chain then.
    "gemini-3.6-flash",
    # Do not re-enable: gemini-2.5-flash was deprecated (2026-11-02) and since
    # 2026-12-01 its requests silently reroute to gemini-3.5-flash-lite, so it
    # adds no capacity; gemini-2.0-flash was shut down on 2026-06-01 and its
    # endpoint no longer exists.
)


def brief_model() -> str:
    return os.environ.get("GEMINI_MODEL", "").strip() or RESEARCH_MODEL


def model_chain() -> tuple[str, ...]:
    """Primary model first (env override wins), then free-tier fallbacks."""
    primary = brief_model()
    return (primary,) + tuple(m for m in FALLBACK_MODELS if m != primary)


SECTION_ORDER: tuple[
    tuple[Literal["domestic", "macroeconomic", "international"], str], ...
] = (
    ("domestic", "Domestic Updates"),
    ("macroeconomic", "Macroeconomic Updates"),
    ("international", "International Updates"),
)

USER_AGENT = "Mozilla/5.0 (compatible; RevenueBrief/1.0; daily revenue digest)"

# (label, url, kind) — kind is one of "html", "rss", "json".
SOURCES: tuple[tuple[str, str, str], ...] = (
    ("RRA", "https://www.rra.gov.rw/", "html"),
    ("MINECOFIN", "https://www.minecofin.gov.rw/news", "html"),
    ("NISR", "https://www.statistics.gov.rw/", "html"),
    ("BNR", "https://www.bnr.rw/news/?lang=en", "json"),
    ("RDB", "https://www.rdb.rw/what-we-do/media", "html"),
    ("The New Times", "https://www.newtimes.co.rw/rss/", "html"),
    ("KT Press", "https://www.ktpress.rw/feed/", "rss"),
)

PER_SOURCE_CHARS = 4000
TOTAL_MATERIAL_CHARS = 48000

MATERIAL_HEADER = "\n\n=== Fetched material (verbatim, per source) ===\n\n"

RESEARCH_PROMPT = """You are a revenue-intelligence researcher for the Rwanda Revenue Authority \
analyst desk. Today is {date} in Kigali (CAT, UTC+2).

Below is raw material fetched this morning directly from Rwandan institutional sites and local \
press feeds: RRA, MINECOFIN, NISR, BNR, RDB, The New Times and KT Press. Sources that failed to \
load are marked, and ordinary site navigation text may appear — ignore it.

Identify the developments in this material from today or the last 48 hours that could affect \
Rwandan tax revenue collection: tax law or administrative changes, VAT matters, inflation and \
macro data, fuel and utility prices, floods or droughts affecting agriculture, industrial and \
construction activity, mining incidents, trade disputes and export shocks, IMF or World Bank \
financing, and formalisation of digital payments.

Return concise factual findings. For each finding give: source institution or outlet, what \
changed (with numbers where available), and the tax heads it plausibly affects. Do not invent \
figures; only use what is present in the material, and say "unverified" when a date or claim \
cannot be confirmed from it. If nothing recent is present in a source, skip that source."""

DRAFT_PROMPT = """You are a senior revenue analyst. Today is {date}. Convert the research \
findings below into a Daily Revenue Intelligence Brief.

Rules:
- Select only the material changes relevant to tax collection; drop routine items.
- "Change" must state the concrete development with figures where available.
- "Impact" names the affected tax head(s) with a direction arrow, e.g. "VAT ↑".
- "Risk Score" is 1-5, where 4-5 means critical for revenue, 3 means moderate.
- "Forecast" direction values are one of: Positive, Negative, Neutral, or a short qualifier.
- "Actions" must list exactly 3 concrete follow-ups for revenue analysts.
- The executive summary bullets must be one sentence each on the highest-impact changes."""

FINDINGS_HEADER = """Research findings for today (from institutional sites and local press):

{findings}"""


class BriefUpdate(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    section: Literal["domestic", "macroeconomic", "international"]
    source: str = Field(description="Institution or outlet, e.g. RRA, NISR, World Bank")
    change: str = Field(
        description="The concrete development, with figures where available"
    )
    impact: str = Field(description="Affected tax head(s) with direction, e.g. 'VAT ↑'")
    risk_score: int = Field(ge=1, le=5, description="1-5; 4-5 critical, 3 moderate")


class RevenueForecast(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    vat: str
    excise: str
    paye: str
    customs: str


class Brief(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    executive_summary: list[str] = Field(
        description="One sentence per highest-impact change"
    )
    updates: list[BriefUpdate] = Field(min_length=1)
    forecast: RevenueForecast
    actions: list[str] = Field(min_length=3, max_length=3)


class BriefInput(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    dry_run: bool = Field(
        default=False,
        description="When true, returns the brief without sending the email",
    )
    recipient: str | None = Field(
        default=None, description="Override the destination email address"
    )


def _separator() -> str:
    return "________________________________________"


def _summary_bullets(updates: list[BriefUpdate]) -> list[str]:
    critical = sum(1 for u in updates if u.risk_score >= 4)
    moderate = sum(1 for u in updates if u.risk_score == 3)
    bullets = []
    if critical:
        bullets.append(
            f"{critical} critical development{'s' if critical != 1 else ''} found."
        )
    if moderate:
        bullets.append(
            f"{moderate} moderate development{'s' if moderate != 1 else ''} found."
        )
    if not bullets:
        bullets.append("No critical or moderate developments found today.")
    return bullets


def render_brief(brief: Brief) -> str:
    lines: list[str] = ["Daily Revenue Intelligence Brief", "", "Executive Summary"]
    lines.extend(f"• {b}" for b in _summary_bullets(brief.updates))
    number = 0
    for section_key, section_title in SECTION_ORDER:
        section_updates = [u for u in brief.updates if u.section == section_key]
        if not section_updates:
            continue
        lines.append(_separator())
        lines.append(section_title)
        for update in section_updates:
            number += 1
            lines.extend(
                [
                    "",
                    f"Update {number}",
                    f"Source: {update.source}",
                    f"Change: {update.change}",
                    f"Impact: {update.impact}",
                    f"Risk Score: {update.risk_score}/5",
                ]
            )
    lines.append(_separator())
    lines.append("Revenue Forecast Implication")
    lines.append("Expected impact:")
    forecast = brief.forecast
    lines.extend(
        [
            f"• VAT: {forecast.vat}",
            f"• Excise: {forecast.excise}",
            f"• PAYE: {forecast.paye}",
            f"• Customs: {forecast.customs}",
        ]
    )
    lines.append(_separator())
    lines.append("Action for Revenue Analysts")
    lines.append("Recommended attention areas:")
    lines.extend(f"{i}. {action}" for i, action in enumerate(brief.actions, start=1))
    return "\n".join(lines)


# Gemini `responseSchema` (OpenAPI subset, uppercase types) for the Brief.
GEMINI_BRIEF_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "executive_summary": {
            "type": "ARRAY",
            "items": {"type": "STRING"},
            "description": "One sentence per highest-impact change",
        },
        "updates": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "section": {
                        "type": "STRING",
                        "enum": ["domestic", "macroeconomic", "international"],
                    },
                    "source": {
                        "type": "STRING",
                        "description": "Institution or outlet, e.g. RRA, NISR, IMF",
                    },
                    "change": {
                        "type": "STRING",
                        "description": "The concrete development, with figures where available",
                    },
                    "impact": {
                        "type": "STRING",
                        "description": "Affected tax head(s) with direction, e.g. 'VAT up'",
                    },
                    "risk_score": {
                        "type": "INTEGER",
                        "description": "1-5; 4-5 critical, 3 moderate",
                    },
                },
                "required": ["section", "source", "change", "impact", "risk_score"],
            },
        },
        "forecast": {
            "type": "OBJECT",
            "properties": {
                "vat": {"type": "STRING"},
                "excise": {"type": "STRING"},
                "paye": {"type": "STRING"},
                "customs": {"type": "STRING"},
            },
            "required": ["vat", "excise", "paye", "customs"],
        },
        "actions": {
            "type": "ARRAY",
            "items": {"type": "STRING"},
            "description": "Exactly 3 concrete follow-ups for revenue analysts",
        },
    },
    "required": ["executive_summary", "updates", "forecast", "actions"],
}


# --------------------------------------------------------------------------
# Direct source fetching (no Mistral web search required)
# --------------------------------------------------------------------------

_SKIP_TAGS = frozenset({"script", "style", "noscript"})
_BLOCK_TAGS = frozenset(
    {
        "p",
        "div",
        "br",
        "li",
        "tr",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "section",
        "article",
        "table",
        "figure",
        "header",
        "footer",
        "nav",
    }
)


class _PageReader(HTMLParser):
    """Collects visible text; anchor texts land in the stream on close."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip = 0
        self._chunks: list[str] = []
        self._anchor_depth = 0
        self._anchor = ""

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in _SKIP_TAGS:
            self._skip += 1
        elif tag == "a":
            self._anchor_depth += 1
        elif tag in _BLOCK_TAGS:
            if self._anchor_depth:
                self._flush_anchor()
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
        elif tag == "a":
            self._flush_anchor()
        elif tag in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        text = data.strip()
        if not text:
            return
        if self._anchor_depth:
            self._anchor = f"{self._anchor} {text}".strip()
        else:
            self._chunks.append(text + " ")

    def _flush_anchor(self) -> None:
        self._anchor_depth = max(0, self._anchor_depth - 1)
        if self._anchor:
            self._chunks.append(self._anchor + "\n")
        self._anchor = ""


def html_to_text(markup: str, max_chars: int = PER_SOURCE_CHARS) -> str:
    """Strip markup to visible text, one line per element."""
    reader = _PageReader()
    reader.feed(markup)
    reader.close()
    lines = [line.strip() for line in "".join(reader._chunks).splitlines()]
    return "\n".join(line for line in lines if line)[:max_chars]


def rss_headlines(xml: str, limit: int = 25) -> str:
    """Extract title/link/pubDate from RSS 2.0 or Atom feeds without a parser lib."""
    import html as htmllib
    import re

    items = re.findall(r"<item[ >].*?</item>|<entry[ >].*?</entry>", xml, re.S)
    lines: list[str] = []
    for item in items[:limit]:
        title = re.search(r"<title[^>]*>(.*?)</title>", item, re.S)
        link = re.search(
            r"<link[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</link>|"
            r"<link[^>]*href=['\"]([^'\"]+)['\"]",
            item,
            re.S,
        )
        pub = re.search(
            r"<pubDate[^>]*>(.*?)</pubDate>|<updated[^>]*>(.*?)</updated>",
            item,
            re.S,
        )
        if not title:
            continue
        title_text = htmllib.unescape(
            re.sub(r"<!\[CDATA\[|\]\]>", "", title.group(1))
        ).strip()
        line = f"- {title_text}"
        if link:
            url = (link.group(1) or link.group(2) or "").strip()
            if url:
                line = f"{line} ({url})"
        if pub:
            date_text = (pub.group(1) or pub.group(2) or "").strip()
            if date_text:
                line = f"{line} [{date_text}]"
        lines.append(line)
    return "\n".join(lines)[:PER_SOURCE_CHARS]


def _json_items(raw: str) -> str:
    """BNR exposes its news list as JSON; pull titles and optional dates."""
    import json

    try:
        data = json.loads(raw)
    except ValueError:
        return raw[:PER_SOURCE_CHARS]
    if isinstance(data, dict):
        data = data.get("data") or data.get("items") or []
    if not isinstance(data, list):
        return raw[:PER_SOURCE_CHARS]
    lines = []
    for item in data:
        if not isinstance(item, dict):
            continue
        title = item.get("title") or item.get("name")
        if not title:
            continue
        date = item.get("date") or item.get("created") or item.get("published_at")
        lines.append(f"- {title} [{date}]" if date else f"- {title}")
    return "\n".join(lines)[:PER_SOURCE_CHARS]


async def fetch_material() -> str:
    """Fetch every configured source concurrently; failures become a marker line."""
    import asyncio
    import warnings

    import httpx

    async def fetch_source(
        client: "httpx.AsyncClient", label: str, url: str, kind: str
    ) -> str:
        try:
            response = await client.get(
                url, headers={"User-Agent": USER_AGENT, "Accept-Language": "en"}
            )
        except Exception as error:  # noqa: BLE001 - one bad site must not kill the run
            return f"== {label} ==\n[fetch failed: {type(error).__name__}]"
        if response.status_code != 200 or not response.text:
            return f"== {label} ==\n[fetch failed: HTTP {response.status_code}]"
        if kind == "rss":
            body = rss_headlines(response.text)
            if not body.strip():
                body = html_to_text(response.text)
        elif kind == "json":
            body = _json_items(response.text)
        else:
            body = html_to_text(response.text)
        if not body.strip():
            body = "[no readable content]"
        return f"== {label} ==\n{body}"

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # some .gov.rw certificates are incomplete
        async with httpx.AsyncClient(
            timeout=20, follow_redirects=True, verify=False
        ) as client:
            blocks = await asyncio.gather(
                *(
                    fetch_source(client, label, url, kind)
                    for label, url, kind in SOURCES
                )
            )
    material = "\n\n".join(blocks)
    return material[:TOTAL_MATERIAL_CHARS]


async def gemini_generate(
    api_key: str,
    model: str,
    prompt: str,
    generation_config: dict | None = None,
    attempts: int = 3,
) -> str:
    """One Google Gemini `generateContent` call, retried on transient errors.

    Free-tier capacity spikes surface as HTTP 429/500/502/503; those are
    retried with a short backoff. Other statuses fail immediately.
    httpx is imported here so importing brief_core stays side-effect free.
    """
    import asyncio
    import httpx

    payload: dict = {"contents": [{"parts": [{"text": prompt}]}]}
    if generation_config:
        payload["generationConfig"] = generation_config
    last_error: RuntimeError | None = None
    for attempt in range(attempts):
        if attempt:
            await asyncio.sleep(5 * attempt)
        try:
            async with httpx.AsyncClient(timeout=240) as client:
                response = await client.post(
                    f"{GEMINI_API_BASE}/{model}:generateContent",
                    headers={"x-goog-api-key": api_key},
                    json=payload,
                )
        except httpx.HTTPError as error:
            last_error = RuntimeError(f"gemini_generate network error: {error}")
            continue
        if response.status_code == 200:
            for candidate in response.json().get("candidates") or []:
                parts = (candidate.get("content") or {}).get("parts") or []
                text = "".join(
                    part.get("text", "") for part in parts if isinstance(part, dict)
                )
                if text.strip():
                    return text
            last_error = RuntimeError("gemini_generate returned no content")
            continue
        last_error = RuntimeError(
            f"gemini_generate failed: HTTP {response.status_code}: {response.text[:300]}"
        )
        if response.status_code not in {429, 500, 502, 503}:
            raise last_error
    assert last_error is not None
    raise last_error


async def gemini_complete(
    api_key: str, prompt: str, generation_config: dict | None = None
) -> str:
    """Try each model in the fallback chain until one answers."""
    errors: list[str] = []
    for model in model_chain():
        try:
            return await gemini_generate(api_key, model, prompt, generation_config)
        except RuntimeError as error:
            errors.append(f"{model}: {error}")
    raise RuntimeError("all Gemini models failed — " + " | ".join(errors))


async def research_findings(api_key: str, date: str) -> str:
    """Fetch sources, then summarize them with the Gemini model."""
    material = await fetch_material()
    prompt = RESEARCH_PROMPT.format(date=date) + MATERIAL_HEADER + material
    text = await gemini_complete(api_key, prompt, {"maxOutputTokens": 4096})
    if not text.strip():
        raise RuntimeError("research returned no content")
    return text


async def draft_brief(api_key: str, findings: str, date: str) -> Brief:
    """Draft the structured Brief from research findings via Gemini JSON mode."""
    prompt = (
        FINDINGS_HEADER.format(findings=findings)
        + "\n\n"
        + DRAFT_PROMPT.format(date=date)
        + "\n\nReturn ONLY the JSON object matching the schema."
    )
    text = await gemini_complete(
        api_key,
        prompt,
        {"responseMimeType": "application/json", "responseSchema": GEMINI_BRIEF_SCHEMA},
    )
    return Brief.model_validate_json(text)
