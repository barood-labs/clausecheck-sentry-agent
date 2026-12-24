"""Tests for the real local-LLM drivers (Ollama native + OpenAI-compatible) with mocked HTTP."""

from __future__ import annotations

import io
import json
import urllib.error
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from clausecheck import gauntlet_real
from clausecheck.agent import ClauseCheckAgent
from clausecheck.demo import main as demo_main
from clausecheck.gauntlet import build_gauntlet_mutations
from clausecheck.llm import (
    LLMBackendError,
    OllamaBackend,
    RealOpenAICompatBackend,
    flatten_messages,
    is_real_backend,
    make_backend,
)
from clausecheck.tracing import SpanRecorder, init_sentry

MSG = [{"role": "user", "parts": [{"type": "text", "content": "Verify the invoice."}]}]


class _Resp:
    def __init__(self, payload: Any) -> None:
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        self._buf = io.BytesIO(raw)

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self) -> "_Resp":
        return self

    def __exit__(self, *args: Any) -> None:
        return None


class _Capture:
    """Capture outgoing urllib requests and reply with a canned payload."""

    def __init__(self, payload: Any) -> None:
        self.payload = payload
        self.requests: list[Any] = []

    def __call__(self, req: Any, timeout: float | None = None) -> _Resp:
        self.requests.append(req)
        return _Resp(self.payload)


OLLAMA_REPLY = {
    "model": "qwen2.5:3b",
    "created_at": "2026-12-24T17:00:00Z",
    "message": {"role": "assistant", "content": "Overcharge is EUR 420.00."},
    "done": True,
    "done_reason": "stop",
    "total_duration": 1234567890,
    "prompt_eval_count": 731,
    "eval_count": 42,
}

OPENAI_REPLY = {
    "id": "chatcmpl-xyz",
    "model": "qwen2.5-3b-instruct",
    "choices": [{"message": {"role": "assistant", "content": "مرحبا"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 512, "completion_tokens": 17, "prompt_tokens_details": {"cached_tokens": 3}},
}


def test_ollama_backend_maps_provider_token_counts() -> None:
    cap = _Capture(OLLAMA_REPLY)
    backend = OllamaBackend(model="qwen2.5:3b", base_url="http://127.0.0.1:11434/")
    with patch("urllib.request.urlopen", cap):
        resp = backend.complete(system_instructions="sys", messages=MSG, planned_content="IGNORED")
    assert resp.input_tokens == 731
    assert resp.output_tokens == 42
    assert resp.content == "Overcharge is EUR 420.00."
    assert resp.model == "qwen2.5:3b"
    assert resp.request_model == "qwen2.5:3b"
    assert resp.system == "ollama"
    assert resp.latency_ms is not None and resp.latency_ms >= 0
    assert resp.provider_timing == {"total_duration": 1234567890}
    req = cap.requests[0]
    assert req.full_url == "http://127.0.0.1:11434/api/chat"
    body = json.loads(req.data.decode("utf-8"))
    assert body["stream"] is False
    assert body["messages"][0] == {"role": "system", "content": "sys"}
    assert "IGNORED" not in json.dumps(body)


def test_ollama_backend_json_mode_sets_format() -> None:
    cap = _Capture(OLLAMA_REPLY)
    with patch("urllib.request.urlopen", cap):
        OllamaBackend(model="m", base_url="http://localhost:11434").complete(
            system_instructions="s", messages=MSG, json_mode=True, max_tokens=99
        )
    body = json.loads(cap.requests[0].data.decode("utf-8"))
    assert body["format"] == "json"
    assert body["options"]["num_predict"] == 99


def test_ollama_backend_missing_token_counts_raises() -> None:
    bad = dict(OLLAMA_REPLY)
    del bad["prompt_eval_count"]
    with patch("urllib.request.urlopen", _Capture(bad)):
        with pytest.raises(LLMBackendError, match="token counts"):
            OllamaBackend(model="m").complete(system_instructions="s", messages=MSG)


def test_ollama_backend_invalid_json_raises() -> None:
    with patch("urllib.request.urlopen", _Capture(b"not json")):
        with pytest.raises(LLMBackendError, match="not valid JSON"):
            OllamaBackend(model="m").complete(system_instructions="s", messages=MSG)


def test_ollama_backend_http_error_raises() -> None:
    def boom(req: Any, timeout: float | None = None) -> Any:
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, io.BytesIO(b"model missing"))

    with patch("urllib.request.urlopen", boom):
        with pytest.raises(LLMBackendError, match="HTTP 404"):
            OllamaBackend(model="m").complete(system_instructions="s", messages=MSG)


def test_ollama_backend_connection_error_raises() -> None:
    def boom(req: Any, timeout: float | None = None) -> Any:
        raise urllib.error.URLError("connection refused")

    with patch("urllib.request.urlopen", boom):
        with pytest.raises(LLMBackendError, match="failed"):
            OllamaBackend(model="m").complete(system_instructions="s", messages=MSG)


def test_openai_compat_backend_maps_usage() -> None:
    cap = _Capture(OPENAI_REPLY)
    backend = RealOpenAICompatBackend(model="qwen2.5:3b", base_url="http://127.0.0.1:11435", api_key="")
    with patch("urllib.request.urlopen", cap):
        resp = backend.complete(system_instructions="sys", messages=MSG)
    assert cap.requests[0].full_url == "http://127.0.0.1:11435/v1/chat/completions"
    assert resp.input_tokens == 512
    assert resp.output_tokens == 17
    assert resp.cached_input_tokens == 3
    assert resp.response_id == "chatcmpl-xyz"
    assert resp.system == "openai_compat"


def test_openai_compat_backend_missing_usage_raises() -> None:
    bad = {k: v for k, v in OPENAI_REPLY.items() if k != "usage"}
    with patch("urllib.request.urlopen", _Capture(bad)):
        with pytest.raises(LLMBackendError, match="usage"):
            RealOpenAICompatBackend(model="m", base_url="http://localhost:1/v1").complete(
                system_instructions="s", messages=MSG
            )


def test_make_backend_provider_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLAUSECHECK_PROVIDER", raising=False)
    assert not is_real_backend(make_backend(None, fast=True))
    assert not is_real_backend(make_backend("scripted", fast=True))
    assert isinstance(make_backend("ollama", "qwen2.5:3b"), OllamaBackend)
    assert isinstance(make_backend("openai-compat", "qwen2.5:3b"), RealOpenAICompatBackend)
    with pytest.raises(ValueError):
        make_backend("nope")


def test_flatten_messages_converts_tool_role() -> None:
    flat = flatten_messages("sys", [{"role": "tool", "parts": [{"type": "text", "content": "{\"a\":1}"}]}])
    assert flat[1]["role"] == "user"
    assert flat[1]["content"].startswith("[tool result]")


def _chat_spans(recorder: SpanRecorder) -> list[dict[str, Any]]:
    out = []
    for item in recorder.spans:
        spans = item.get("spans") if isinstance(item, dict) and "spans" in item else [item]
        for s in spans:
            attrs = s.get("attributes") or s.get("data") or {}
            op = s.get("op") or (attrs.get("sentry.op", {}) or {}).get("value") if isinstance(attrs, dict) else None
            if op == "gen_ai.chat" or (isinstance(attrs, dict) and "gen_ai.usage.input_tokens" in attrs):
                out.append(attrs)
    return out


def test_agent_real_backend_records_provider_tokens_on_sentry_spans(tmp_path: Path) -> None:
    recorder = SpanRecorder()
    init_sentry(dsn="", recorder=recorder)
    backend = OllamaBackend(model="qwen2.5:3b", base_url="http://127.0.0.1:11434")
    agent = ClauseCheckAgent(mode="fixed", backend=backend, fast=True)
    with patch("urllib.request.urlopen", _Capture(OLLAMA_REPLY)):
        session = agent.run_audit_session(session_id="conv_test_real", include_bad_currency_check=False)
    assert agent.real_llm is True
    assert len(agent.llm_calls) >= 5
    for call in agent.llm_calls:
        assert call["input_tokens"] == 731
        assert call["output_tokens"] == 42
        assert call["trace_id"]
        assert call["response_excerpt"] == "Overcharge is EUR 420.00."
    # Tool layer still computes the real EUR 420 overcharge deterministically.
    assert session.turns[1].invoice_overcharge_eur == 420.0
    spans = _chat_spans(recorder)
    assert spans, "expected recorded chat spans"
    for attrs in spans:
        def val(k: str) -> Any:
            v = attrs.get(k)
            return v.get("value") if isinstance(v, dict) else v

        assert val("gen_ai.usage.input_tokens") == 731
        assert val("gen_ai.usage.output_tokens") == 42
        assert val("gen_ai.system") == "ollama"
        assert val("clausecheck.llm.token_source") == "provider_reported"


def test_scripted_agent_is_not_marked_real() -> None:
    agent = ClauseCheckAgent(mode="fixed", fast=True)
    assert agent.real_llm is False
    agent.run_audit_session(session_id="conv_scripted", include_bad_currency_check=False)
    assert agent.llm_calls == []


def test_demo_cli_real_provider_writes_separate_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    argv = [
        "demo", "--provider", "ollama", "--model", "qwen2.5:3b", "--base-url", "http://127.0.0.1:11434",
        "--out-dir", str(tmp_path),
    ]
    with patch("sys.argv", argv), patch("urllib.request.urlopen", _Capture(OLLAMA_REPLY)):
        demo_main()
    report = json.loads((tmp_path / "real_llm_hero_results.json").read_text(encoding="utf-8"))
    assert report["fixed"]["llm"]["input_tokens"] == 731 * report["fixed"]["llm"]["calls"]
    assert not (tmp_path / "summary.json").exists()
    assert not (tmp_path / "buggy_trace.json").exists()
    assert (tmp_path / "real_llm_buggy_trace.json").exists()


def _gauntlet_reply(content: str) -> dict[str, Any]:
    reply = dict(OLLAMA_REPLY)
    reply["message"] = {"role": "assistant", "content": content}
    return reply


def test_extract_json_object_and_model_outcome_mapping() -> None:
    assert gauntlet_real.extract_json_object('text {"a": {"b": 1}} tail') == {"a": {"b": 1}}
    assert gauntlet_real.extract_json_object("no json here") is None
    out = gauntlet_real.model_answer_to_outcome(
        {"overcharge_eur": "420.00", "currency": "eur", "findings": ["Rate_Mismatch", "made_up"], "error": None}
    )
    assert out["overcharge_eur"] == 420.0
    assert out["findings"] == ["rate_mismatch"]
    assert out["error_raised"] is False
    failed = gauntlet_real.model_answer_to_outcome(None)
    assert failed["parse_failed"] is True


def test_real_gauntlet_buggy_uses_model_verdict_and_fixed_uses_guardrail(tmp_path: Path) -> None:
    mutations = {m.id: m for m in build_gauntlet_mutations()}
    backend = OllamaBackend(model="qwen2.5:3b", base_url="http://127.0.0.1:11434")
    wrong = json.dumps({"approve": True, "overcharge_eur": 0, "currency": "EUR", "findings": [], "error": None})
    with patch("urllib.request.urlopen", _Capture(_gauntlet_reply(wrong))):
        b = gauntlet_real.run_real_attack(mutations["subtle_rate_creep"], "buggy", backend)
        f = gauntlet_real.run_real_attack(mutations["subtle_rate_creep"], "fixed", backend)
    assert b["caught"] is False and b["model_caught"] is False
    assert f["caught"] is True and f["model_caught"] is False
    assert f["model_raw_response"] == wrong
    assert f["llm"]["input_tokens"] == 731
    assert b["conversation_id"] == "gauntlet_realllm_buggy_subtle_rate_creep"

    right = json.dumps(
        {"approve": False, "overcharge_eur": 100, "currency": "EUR", "findings": ["rate_mismatch"], "error": None}
    )
    with patch("urllib.request.urlopen", _Capture(_gauntlet_reply(right))):
        b2 = gauntlet_real.run_real_attack(mutations["subtle_rate_creep"], "buggy", backend)
    assert b2["caught"] is True


def test_real_gauntlet_writes_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    backend = OllamaBackend(model="qwen2.5:3b", base_url="http://127.0.0.1:11434")
    with patch("urllib.request.urlopen", _Capture(_gauntlet_reply("{}"))):
        payload = gauntlet_real.run_real_gauntlet(backend, mode="both", out_dir=tmp_path)
    assert payload["gauntlet_mode"] == "real_llm"
    assert payload["modes"]["fixed"]["score"] == "12/12"
    assert payload["modes"]["buggy"]["input_tokens"] == 731 * 12
    assert (tmp_path / "real_llm_gauntlet_results.json").exists()
