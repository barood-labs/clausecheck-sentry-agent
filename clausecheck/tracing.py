"""Sentry 3.x Agent Tracing setup, local envelope recorder, and metrics analyzer."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any

import sentry_sdk
import sentry_sdk.ai
from sentry_sdk.transport import Transport

# Approximate per-1M-token USD pricing for transparent cost analysis
MODEL_PRICING_PER_1M: dict[str, dict[str, float]] = {
    "gpt-4o-mini": {"input": 0.15, "cached_input": 0.075, "output": 0.60},
    "gpt-4o": {"input": 2.50, "cached_input": 1.25, "output": 10.00},
    "llama-3.3-70b-versatile": {"input": 0.59, "cached_input": 0.59, "output": 0.79},
}


def estimate_cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int = 0,
) -> float:
    rates = MODEL_PRICING_PER_1M.get(model, MODEL_PRICING_PER_1M["gpt-4o-mini"])
    non_cached = max(0, input_tokens - cached_input_tokens)
    cost = (
        (non_cached / 1_000_000) * rates["input"]
        + (cached_input_tokens / 1_000_000) * rates["cached_input"]
        + (output_tokens / 1_000_000) * rates["output"]
    )
    return round(cost, 6)


@dataclass
class SpanRecorder:
    """Captures real Sentry 3.x v2 streaming span envelopes in memory."""

    spans: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)

    def clear(self) -> None:
        self.spans.clear()
        self.events.clear()

    def record_envelope(self, envelope: Any) -> None:
        for item in envelope.items:
            item_type = item.headers.get("type")
            raw = item.get_bytes().decode("utf-8", errors="replace")
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if item_type == "span" and isinstance(payload, dict) and "items" in payload:
                self.spans.extend(payload["items"])
            elif item_type == "event":
                self.events.append(payload)


class RecordingTransport(Transport):
    """Offline Sentry transport that stores real Sentry envelopes without network calls."""

    def __init__(self, recorder: SpanRecorder) -> None:
        super().__init__()
        self.recorder = recorder

    def capture_envelope(self, envelope: Any) -> None:
        self.recorder.record_envelope(envelope)


def init_sentry(
    dsn: str | None = None,
    *,
    environment: str | None = None,
    release: str | None = None,
    recorder: SpanRecorder | None = None,
    debug: bool = False,
) -> dict[str, Any]:
    """Initialize Sentry SDK 3.x with Agent Tracing enabled.

    If SENTRY_DSN is set (or passed), sends real traces to Sentry Cloud.
    Otherwise uses RecordingTransport with a placeholder DSN so sentry-sdk runs
    its full GenAI span serialization pipeline offline at $0 cost.
    """
    resolved_dsn = (dsn if dsn is not None else os.getenv("SENTRY_DSN", "")).strip()
    env = environment or os.getenv("SENTRY_ENVIRONMENT", "dev")
    rel = release or os.getenv("SENTRY_RELEASE", "clausecheck@0.1.0")

    live_mode = bool(resolved_dsn)
    init_kwargs: dict[str, Any] = {
        "dsn": resolved_dsn or "https://offlinePublicKey@o0.ingest.sentry.io/0",
        "environment": env,
        "release": rel,
        "traces_sample_rate": 1.0,
        # sentry-sdk 3.x replaced send_default_pii with data_collection; user_info=True is the equivalent.
        "data_collection": {"user_info": True, "gen_ai": {"inputs": True, "outputs": True}},
        "debug": debug,
    }

    if not live_mode:
        if recorder is None:
            recorder = SpanRecorder()
        init_kwargs["transport"] = RecordingTransport(recorder)

    sentry_sdk.init(**init_kwargs)
    return {"live_mode": live_mode, "environment": env, "release": rel, "recorder": recorder}


def _attr(span: dict[str, Any], key: str, default: Any = None) -> Any:
    attrs = span.get("attributes") or {}
    entry = attrs.get(key)
    if isinstance(entry, dict) and "value" in entry:
        return entry["value"]
    return default


def summarize_recorded_spans(spans: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute agent-level metrics directly from captured Sentry v2 span payloads."""
    invoke_spans = [s for s in spans if _attr(s, "sentry.op") == "gen_ai.invoke_agent"]
    chat_spans = [s for s in spans if _attr(s, "sentry.op") == "gen_ai.chat"]
    tool_spans = [s for s in spans if _attr(s, "sentry.op") == "gen_ai.execute_tool"]

    total_input_tokens = sum(int(_attr(s, "gen_ai.usage.input_tokens", 0) or 0) for s in chat_spans)
    total_output_tokens = sum(int(_attr(s, "gen_ai.usage.output_tokens", 0) or 0) for s in chat_spans)
    total_cached_tokens = sum(
        int(_attr(s, "gen_ai.usage.cache_read.input_tokens", 0) or 0) for s in chat_spans
    )

    chat_latency_ms = sum(
        max(0.0, (float(s["end_timestamp"]) - float(s["start_timestamp"])) * 1000.0)
        for s in chat_spans
    )
    tool_latency_ms = sum(
        max(0.0, (float(s["end_timestamp"]) - float(s["start_timestamp"])) * 1000.0)
        for s in tool_spans
    )
    agent_latency_ms = sum(
        max(0.0, (float(s["end_timestamp"]) - float(s["start_timestamp"])) * 1000.0)
        for s in invoke_spans
    )

    chat_span_ids = {s["span_id"] for s in chat_spans}
    nested_tools_under_chat = [
        s for s in tool_spans if s.get("parent_span_id") in chat_span_ids
    ]

    tool_error_spans = [s for s in tool_spans if s.get("status") == "error"]
    conv_ids = sorted(
        {
            str(_attr(s, "gen_ai.conversation.id"))
            for s in spans
            if _attr(s, "gen_ai.conversation.id")
        }
    )

    models = sorted(
        {
            str(_attr(s, "gen_ai.request.model"))
            for s in chat_spans
            if _attr(s, "gen_ai.request.model")
        }
    )
    primary_model = models[0] if models else "gpt-4o-mini"
    est_cost = estimate_cost_usd(
        primary_model,
        total_input_tokens,
        total_output_tokens,
        total_cached_tokens,
    )

    tool_counts: dict[str, int] = {}
    for s in tool_spans:
        tname = str(_attr(s, "gen_ai.tool.name", "unknown"))
        tool_counts[tname] = tool_counts.get(tname, 0) + 1

    return {
        "total_spans": len(spans),
        "invoke_agent_spans": len(invoke_spans),
        "chat_spans": len(chat_spans),
        "tool_spans": len(tool_spans),
        "tool_counts": tool_counts,
        "tool_error_spans": len(tool_error_spans),
        "nested_tools_under_chat": len(nested_tools_under_chat),
        "conversation_ids": conv_ids,
        "unique_conversations": len(conv_ids),
        "input_tokens": total_input_tokens,
        "cached_input_tokens": total_cached_tokens,
        "output_tokens": total_output_tokens,
        "total_tokens": total_input_tokens + total_output_tokens,
        "estimated_cost_usd": est_cost,
        "chat_latency_ms": round(chat_latency_ms, 2),
        "tool_latency_ms": round(tool_latency_ms, 2),
        "agent_latency_ms": round(agent_latency_ms, 2),
    }
