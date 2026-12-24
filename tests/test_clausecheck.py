"""Automated tests validating ClauseCheck behavior and real Sentry 3.x GenAI span envelopes."""

from __future__ import annotations

import pytest

from clausecheck.agent import ClauseCheckAgent
from clausecheck.tracing import (
    SpanRecorder,
    _attr,
    estimate_cost_usd,
    init_sentry,
    summarize_recorded_spans,
)


def _run_session(mode: str, session_id: str) -> tuple[SpanRecorder, dict, object]:
    recorder = SpanRecorder()
    init_sentry(dsn="", environment=f"test-{mode}", recorder=recorder)
    agent = ClauseCheckAgent(mode=mode, fast=True)
    session = agent.run_audit_session(session_id=session_id)
    metrics = summarize_recorded_spans(recorder.spans)
    return recorder, metrics, session


def test_buggy_mode_reproduces_all_three_bugs() -> None:
    recorder, metrics, session = _run_session("buggy", "conv_test_buggy")

    # Bug 1: Full SOW re-injected every turn -> massive token bloat, zero prompt cache
    assert metrics["input_tokens"] == 24195
    assert metrics["cached_input_tokens"] == 0

    # Bug 2: 3x verify_invoice_math soft-error retry with status="ok" & missed overcharge
    assert metrics["tool_counts"]["verify_invoice_math"] == 3
    assert metrics["tool_error_spans"] == 0
    verify_spans = [
        s for s in recorder.spans
        if _attr(s, "sentry.op") == "gen_ai.execute_tool"
        and _attr(s, "gen_ai.tool.name") == "verify_invoice_math"
    ]
    assert len(verify_spans) == 3
    assert all(s.get("status") == "ok" for s in verify_spans)
    assert session.turns[1].invoice_overcharge_eur == 0.0
    assert session.bad_currency_error_caught is False

    # Bug 3: Fragmented per-turn conversation IDs + load_document nested inside gen_ai.chat
    assert metrics["unique_conversations"] == 3
    assert metrics["conversation_ids"] == [
        "conv_test_buggy_t1",
        "conv_test_buggy_t2",
        "conv_test_buggy_t3",
    ]
    assert metrics["nested_tools_under_chat"] == 1
    chat_ids = {s["span_id"] for s in recorder.spans if _attr(s, "sentry.op") == "gen_ai.chat"}
    load_spans = [
        s for s in recorder.spans
        if _attr(s, "gen_ai.tool.name") == "load_document"
    ]
    assert len(load_spans) == 1
    assert load_spans[0]["parent_span_id"] in chat_ids


def test_fixed_mode_verifies_all_three_fixes() -> None:
    buggy_rec, buggy_metrics, _ = _run_session("buggy", "conv_cmp_buggy")
    fixed_rec, fixed_metrics, fixed_session = _run_session("fixed", "conv_northwind_fixed_001")
    del buggy_rec

    # Fix 1: >90% input token drop + prompt-cache hits + lower estimated cost
    assert fixed_metrics["input_tokens"] == 1746
    reduction_pct = (1 - fixed_metrics["input_tokens"] / buggy_metrics["input_tokens"]) * 100.0
    assert reduction_pct > 90.0
    assert fixed_metrics["cached_input_tokens"] == 255
    assert fixed_metrics["estimated_cost_usd"] < buggy_metrics["estimated_cost_usd"]

    # Fix 2: Single verify_invoice_math in turn 2 catches EUR 420.00 / USD 453.60,
    # plus explicit CurrencyRateLookupError guardrail span on inv_bad_currency
    assert fixed_session.turns[1].tool_calls_executed == ["verify_invoice_math"]
    assert fixed_session.turns[1].invoice_overcharge_eur == 420.0
    assert fixed_session.turns[1].invoice_overcharge_usd == 453.6
    assert fixed_session.bad_currency_error_caught is True
    assert fixed_metrics["tool_error_spans"] == 1

    error_spans = [
        s for s in fixed_rec.spans
        if _attr(s, "sentry.op") == "gen_ai.execute_tool" and s.get("status") == "error"
    ]
    assert len(error_spans) == 1
    assert _attr(error_spans[0], "error.type") == "CurrencyRateLookupError"
    assert _attr(error_spans[0], "gen_ai.tool.name") == "verify_invoice_math"

    # Fix 3: Unified conversation ID across all 3 audit turns + sibling spans
    assert [t.conversation_id for t in fixed_session.turns] == [
        "conv_northwind_fixed_001",
        "conv_northwind_fixed_001",
        "conv_northwind_fixed_001",
    ]
    assert fixed_metrics["nested_tools_under_chat"] == 0
    invoke_ids = {s["span_id"] for s in fixed_rec.spans if _attr(s, "sentry.op") == "gen_ai.invoke_agent"}
    for s in fixed_rec.spans:
        op = _attr(s, "sentry.op")
        if op in ("gen_ai.chat", "gen_ai.execute_tool"):
            assert s.get("parent_span_id") in invoke_ids


def test_span_attributes_conform_to_sentry_genai_conventions() -> None:
    recorder, _, _ = _run_session("fixed", "conv_schema_check")
    chat_spans = [s for s in recorder.spans if _attr(s, "sentry.op") == "gen_ai.chat"]
    tool_spans = [s for s in recorder.spans if _attr(s, "sentry.op") == "gen_ai.execute_tool"]

    assert len(chat_spans) == 6
    assert len(tool_spans) == 12
    for cs in chat_spans:
        assert _attr(cs, "gen_ai.operation.name") == "chat"
        assert _attr(cs, "gen_ai.agent.name") == "clausecheck-v2-fixed"
        assert _attr(cs, "gen_ai.request.model") == "gpt-4o-mini"
        assert int(_attr(cs, "gen_ai.usage.input_tokens", 0)) > 0
        assert int(_attr(cs, "gen_ai.usage.output_tokens", 0)) > 0
        assert _attr(cs, "gen_ai.conversation.id") is not None
        assert _attr(cs, "user.id") == "user_satr_freelancer"

    for ts in tool_spans:
        assert _attr(ts, "gen_ai.operation.name") == "execute_tool"
        assert _attr(ts, "gen_ai.tool.name") is not None
        assert _attr(ts, "gen_ai.tool.call.arguments") is not None


def test_invalid_agent_mode_raises() -> None:
    with pytest.raises(ValueError, match="mode must be"):
        ClauseCheckAgent(mode="invalid")


def test_estimate_cost_usd_models_and_cache_discount() -> None:
    no_cache = estimate_cost_usd("gpt-4o-mini", input_tokens=100_000, output_tokens=10_000, cached_input_tokens=0)
    with_cache = estimate_cost_usd("gpt-4o-mini", input_tokens=100_000, output_tokens=10_000, cached_input_tokens=50_000)
    assert with_cache < no_cache

    gpt4o_cost = estimate_cost_usd("gpt-4o", input_tokens=100_000, output_tokens=10_000)
    assert gpt4o_cost > no_cache

    fallback_cost = estimate_cost_usd("unknown-model-xyz", input_tokens=100_000, output_tokens=10_000)
    assert fallback_cost == no_cache


def test_span_recorder_clear_and_empty_summary() -> None:
    recorder = SpanRecorder()
    recorder.spans.append({"span_id": "abc"})
    recorder.events.append({"event_id": "evt"})
    recorder.clear()
    assert recorder.spans == []
    assert recorder.events == []

    summary = summarize_recorded_spans([])
    assert summary["total_spans"] == 0
    assert summary["input_tokens"] == 0
    assert summary["tool_error_spans"] == 0
    assert summary["unique_conversations"] == 0
