"""Tests for the Daily Revenue Intelligence Brief workflow.

External effects (source fetching, Gemini model calls, Gmail SMTP) are
mocked; the deterministic orchestration and rendered output are asserted.
"""

import asyncio
import smtplib
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from mistralai.workflows.testing import create_test_worker

from worker.workflows import revenue_brief as rb
from worker.workflows import brief_core
from worker.workflows.revenue_brief import (
    Brief,
    BriefUpdate,
    RevenueForecast,
    RevenueIntelligenceBrief,
    render_brief,
)

WORKFLOW_EXECUTION_TIMEOUT = timedelta(seconds=10)

SAMPLE_BRIEF = Brief(
    executive_summary=[
        "RRA overhaul of VAT refund handling lifts import VAT.",
        "October CPI jump pressures real consumption.",
    ],
    updates=[
        BriefUpdate(
            section="domestic",
            source="RRA",
            change="VAT Deferral Facility replaces exemption on imported raw materials.",
            impact="Import VAT ↑",
            risk_score=5,
        ),
        BriefUpdate(
            section="macroeconomic",
            source="NISR",
            change="Urban CPI rose from 17.2% to 19.5%.",
            impact="VAT and Excise ↑",
            risk_score=4,
        ),
        BriefUpdate(
            section="international",
            source="IMF",
            change="ECF first review of about $35.7m pending.",
            impact="Donor-financed spending",
            risk_score=3,
        ),
    ],
    forecast=RevenueForecast(
        vat="Positive", excise="Positive", paye="Neutral", customs="Positive"
    ),
    actions=[
        "Track VAT refund retention.",
        "Model real vs nominal VAT gap.",
        "Watch export distress.",
    ],
)


def _mock_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        brief_core,
        "research_findings",
        AsyncMock(return_value="RRA: VAT update. NISR: CPI up 2 points."),
    )
    monkeypatch.setattr(brief_core, "draft_brief", AsyncMock(return_value=SAMPLE_BRIEF))
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")


async def test_research_findings_wires_material_into_prompt(monkeypatch) -> None:
    monkeypatch.setattr(
        brief_core, "fetch_material", AsyncMock(return_value="== RRA ==\nheadline one")
    )
    captured = {}

    async def fake_complete(api_key: str, prompt: str, config) -> str:
        captured["api_key"] = api_key
        captured["prompt"] = prompt
        captured["config"] = config
        return "findings text"

    monkeypatch.setattr(brief_core, "gemini_complete", fake_complete)

    out = await brief_core.research_findings("key-123", "Monday 12 May 2026")

    assert out == "findings text"
    assert captured["api_key"] == "key-123"
    assert "Monday 12 May 2026" in captured["prompt"]
    assert "== RRA ==\nheadline one" in captured["prompt"]
    assert "responseSchema" not in (captured["config"] or {})


async def test_draft_brief_parses_schema_constrained_json(monkeypatch) -> None:
    captured = {}

    async def fake_complete(api_key: str, prompt: str, config) -> str:
        captured["prompt"] = prompt
        captured["config"] = config
        return SAMPLE_BRIEF.model_dump_json()

    monkeypatch.setattr(brief_core, "gemini_complete", fake_complete)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    result = await brief_core.draft_brief(
        "key-123", "RRA: VAT update.", "Monday 12 May 2026"
    )

    assert result == SAMPLE_BRIEF
    assert "RRA: VAT update." in captured["prompt"]
    assert captured["config"]["responseMimeType"] == "application/json"
    assert captured["config"]["responseSchema"] == brief_core.GEMINI_BRIEF_SCHEMA


async def test_gemini_complete_falls_back_to_next_model(monkeypatch) -> None:
    calls: list[str] = []

    async def fake_generate(api_key: str, model: str, prompt: str, config, attempts=3):
        calls.append(model)
        if model == brief_core.FALLBACK_MODELS[0]:
            raise RuntimeError("gemini_generate failed: HTTP 503: overloaded")
        return "answered by fallback"

    monkeypatch.setattr(brief_core, "gemini_generate", fake_generate)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    out = await brief_core.gemini_complete("key-123", "prompt text", None)

    assert out == "answered by fallback"
    assert calls == list(brief_core.model_chain()[:2])


def test_model_chain_puts_env_override_first(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_MODEL", "gemini-custom-model")
    chain = brief_core.model_chain()
    assert chain[0] == "gemini-custom-model"
    assert chain == ("gemini-custom-model",) + brief_core.FALLBACK_MODELS


def test_html_to_text_strips_markup() -> None:
    markup = (
        "<html><head><title>News</title></head><body>"
        "<script>var tracked = 1;</script>"
        "<nav><a href='/menu'>Menu item filler</a></nav>"
        "<a href='/n1'>Corridor upgrade boosts trade</a>"
        "</body></html>"
    )
    text = brief_core.html_to_text(markup)
    assert "Corridor upgrade boosts trade" in text
    assert "var tracked" not in text


def test_rss_headlines_extracts_titles() -> None:
    xml = (
        "<rss><channel>"
        "<item><title>Kigali port volumes rise</title>"
        "<link><![CDATA[https://ktpress.example/post-1]]></link>"
        "<pubDate>Thu, 14 May 2026 07:00:00 +0000</pubDate></item>"
        "</channel></rss>"
    )
    out = brief_core.rss_headlines(xml)
    assert "- Kigali port volumes rise (https://ktpress.example/post-1)" in out
    assert "[Thu, 14 May 2026" in out


async def test_dry_run_renders_brief_without_email(temporal_env, monkeypatch) -> None:
    _mock_model(monkeypatch)
    async with create_test_worker(
        temporal_env,
        workflows=[RevenueIntelligenceBrief],
        activities=[
            rb.current_kigali_date,
            rb.collect_intelligence,
            rb.draft_brief,
            rb.send_email,
        ],
    ):
        handle = await temporal_env.client.start_workflow(
            "revenue-intelligence-brief",
            {"dry_run": True},
            id="test-brief-dry-run",
            task_queue="test-task-queue",
            execution_timeout=WORKFLOW_EXECUTION_TIMEOUT,
        )
        result = await asyncio.wait_for(handle.result(), timeout=15)

    rendered = result["result"]
    assert "Sent to:" not in rendered
    assert "Daily Revenue Intelligence Brief" in rendered
    assert "Source: RRA" in rendered
    assert "Risk Score: 5/5" in rendered


def test_render_matches_brief_format() -> None:
    rendered = render_brief(SAMPLE_BRIEF)
    assert rendered.startswith("Daily Revenue Intelligence Brief")
    assert "Executive Summary" in rendered
    assert "2 critical developments found." in rendered
    assert "1 moderate development found." in rendered
    assert "Domestic Updates" in rendered
    assert "Macroeconomic Updates" in rendered
    assert "International Updates" in rendered
    assert "Update 3" in rendered
    assert "\u2022 VAT: Positive" in rendered
    assert "Recommended attention areas:" in rendered
    assert "1. Track VAT refund retention." in rendered


def test_render_handles_no_critical() -> None:
    quiet = SAMPLE_BRIEF.model_copy(
        update={
            "updates": [
                u.model_copy(update={"risk_score": 2}) for u in SAMPLE_BRIEF.updates
            ]
        }
    )
    assert "No critical or moderate developments found today." in render_brief(quiet)


async def test_send_email_uses_smtp_with_secret(temporal_env, monkeypatch) -> None:
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "test-secret-value")
    captured = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            captured["host"] = host
            captured["port"] = port

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def login(self, user, password):
            captured["user"] = user
            captured["password"] = password

        def send_message(self, message):
            captured["to"] = message["To"]
            captured["subject"] = message["Subject"]

    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    to_address = await asyncio.wait_for(
        rb.send_email("test@example.com", "Brief Subject", "Body line"), 5
    )
    assert to_address == "test@example.com"
    assert captured["host"] == rb.SMTP_HOST
    assert captured["password"] == "test-secret-value"
    assert captured["subject"] == "Brief Subject"


async def test_send_email_requires_secret(temporal_env, monkeypatch) -> None:
    monkeypatch.delenv("GMAIL_APP_PASSWORD", raising=False)
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)
    with pytest.raises(rb.workflows.WorkflowError):
        await asyncio.wait_for(
            rb.send_email("test@example.com", "Brief Subject", "Body line"), 5
        )


async def test_send_email_uses_brevo_relay(temporal_env, monkeypatch) -> None:
    """Non-465 ports route through SMTP+STARTTLS with the Brevo credentials."""
    monkeypatch.setenv("SMTP_HOST", "smtp-relay.brevo.com")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_LOGIN", "brevo-user@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", "brevo-smtp-key")
    captured = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            captured["host"] = host
            captured["port"] = port

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self):
            captured["starttls"] = True

        def login(self, user, password):
            captured["user"] = user
            captured["password"] = password

        def send_message(self, message):
            captured["to"] = message["To"]

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    await asyncio.wait_for(
        rb.send_email("test@example.com", "Brief Subject", "Body line"), 5
    )
    assert captured["host"] == "smtp-relay.brevo.com"
    assert captured["port"] == 587
    assert captured["starttls"] is True
    assert captured["user"] == "brevo-user@example.com"
    assert captured["password"] == "brevo-smtp-key"
    assert captured["to"] == "test@example.com"
