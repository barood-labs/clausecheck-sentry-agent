"""Automated tests validating ClauseCheck behavior and real Sentry 3.x GenAI span envelopes."""

from __future__ import annotations

import pytest

from clausecheck.agent import ClauseCheckAgent
from clausecheck.tools import CurrencyRateLookupError, verify_invoice_math
from clausecheck.tracing import SpanRecorder, init_sentry, summarize_recorded_spans


def test_verify_invoice_math_buggy_vs_fixed() -> None:
    buggy_res = verify_invoice_math("inv_eu_2026_09", buggy=True)
    assert buggy_res["ok"] is False
    assert buggy_res["error"] == "rate_unavailable"

    fixed_res = verify_invoice_math("inv_eu_2026_09", buggy=False)
    assert fixed_res["ok"] is True
    assert fixed_res["overcharge_eur"] == 420.0
    assert fixed_res["overcharge_usd"] == 453.6
    assert fixed_res["expected_total_eur"] == 2280.0
    assert len(fixed_res["discrepancies"]) == 2

    with pytest.raises(CurrencyRateLookupError):
        verify_invoice_math("inv_bad_currency", buggy=False)


def test_buggy_vs_fixed_sentry_spans() -> None:
    buggy_recorder = SpanRecorder()
    init_sentry(dsn="", environment="test-buggy", recorder=buggy_recorder)
    buggy_agent = ClauseCheckAgent(mode="buggy", fast=True)
    buggy_session = buggy_agent.run_audit_session(session_id="conv_test_buggy")
    buggy_metrics = summarize_recorded_spans(buggy_recorder.spans)

    fixed_recorder = SpanRecorder()
    init_sentry(dsn="", environment="test-fixed", recorder=fixed_recorder)
    fixed_agent = ClauseCheckAgent(mode="fixed", fast=True)
    fixed_session = fixed_agent.run_audit_session(session_id="conv_test_fixed")
    fixed_metrics = summarize_recorded_spans(fixed_recorder.spans)

    # 1. Context bloat fixed: >70% fewer input tokens in fixed mode
    assert buggy_metrics["input_tokens"] > fixed_metrics["input_tokens"] * 3
    assert fixed_metrics["cached_input_tokens"] > 0
    assert fixed_metrics["estimated_cost_usd"] < buggy_metrics["estimated_cost_usd"]

    # 2. Silent broken tool retry loop fixed
    assert buggy_metrics["tool_counts"]["verify_invoice_math"] == 3
    assert buggy_metrics["tool_error_spans"] == 0  # swallowed silently!
    assert buggy_session.turns[1].invoice_overcharge_eur == 0.0

    # Fixed mode: 1 successful invoice verification + 1 explicit guardrail error span
    assert fixed_session.turns[1].invoice_overcharge_eur == 420.0
    assert fixed_session.turns[1].invoice_overcharge_usd == 453.6
    assert fixed_session.bad_currency_error_caught is True
    assert fixed_metrics["tool_error_spans"] == 1

    # 3. Conversation grouping & span hierarchy fixed
    assert buggy_metrics["unique_conversations"] == 3
    assert buggy_metrics["nested_tools_under_chat"] == 1
    assert fixed_metrics["nested_tools_under_chat"] == 0
    # All 3 audit turns share one conversation ID in fixed mode
    assert len({t.conversation_id for t in fixed_session.turns}) == 1
    assert fixed_session.turns[0].conversation_id == "conv_test_fixed"
