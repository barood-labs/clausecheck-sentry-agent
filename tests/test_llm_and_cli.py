"""Tests for LLM backends (deterministic + mocked OpenAI-compatible), CLI demo, and HTML report builder."""

from __future__ import annotations

import io
import json
import sys
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from clausecheck.demo import main as demo_main
from clausecheck.llm import DeterministicBackend, OpenAICompatibleBackend, approx_tokens
from clausecheck.report import build_report


class _MockHTTPResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self) -> _MockHTTPResponse:
        return self

    def __exit__(self, *args: Any) -> None:
        return None


class _ValidatingHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.scripts: int = 0
        self.styles: int = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        if tag == "script":
            self.scripts += 1
        elif tag == "style":
            self.styles += 1


def test_deterministic_backend_token_estimation_and_prompt_cache() -> None:
    assert approx_tokens("abcd" * 10) == 10
    assert approx_tokens("") == 1

    backend = DeterministicBackend(model="gpt-4o-mini", fast=True)
    msg = [{"role": "user", "parts": [{"type": "text", "content": "Audit this SOW."}]}]

    r1 = backend.complete(
        system_instructions="You are ClauseCheck. " * 20,
        messages=msg,
        planned_content="First response",
        enable_prompt_cache=True,
    )
    r2 = backend.complete(
        system_instructions="You are ClauseCheck. " * 20,
        messages=msg,
        planned_content="Second response",
        enable_prompt_cache=True,
    )
    assert r1.cached_input_tokens == 0
    assert r2.cached_input_tokens > 0
    assert r1.response_id == "chatcmpl_local_0001"
    assert r2.response_id == "chatcmpl_local_0002"
    assert r1.finish_reason == "stop"


def test_openai_compatible_backend_api_key_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)

    with pytest.raises(RuntimeError, match="OPENAI_API_KEY is required"):
        OpenAICompatibleBackend(model="gpt-4o-mini", api_key="", base_url="https://api.openai.com/v1")

    # Local Ollama / localhost endpoints do not require an API key
    local = OpenAICompatibleBackend(model="llama3.2", api_key="", base_url="http://localhost:11434/v1")
    assert local.base_url == "http://localhost:11434/v1"


def test_openai_compatible_backend_mocked_http_completion() -> None:
    captured: dict[str, Any] = {}

    def fake_urlopen(req: Any, timeout: int = 30) -> _MockHTTPResponse:
        captured["url"] = req.full_url
        captured["auth"] = req.get_header("Authorization")
        captured["body"] = json.loads(req.data.decode("utf-8"))
        captured["timeout"] = timeout
        return _MockHTTPResponse(
            {
                "id": "chatcmpl_mock_999",
                "model": "llama-3.3-70b-versatile",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "Overcharge EUR 420.00 detected."},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 312,
                    "completion_tokens": 44,
                    "prompt_tokens_details": {"cached_tokens": 64},
                },
            }
        )

    backend = OpenAICompatibleBackend(
        model="llama-3.3-70b-versatile",
        api_key="test-placeholder-key",
        base_url="https://api.example.invalid/openai/v1/",
    )

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        res = backend.complete(
            system_instructions="You are ClauseCheck.",
            messages=[{"role": "user", "parts": [{"type": "text", "content": "Verify inv_eu_2026_09."}]}],
        )

    assert captured["url"] == "https://api.example.invalid/openai/v1/chat/completions"
    assert captured["auth"] == "Bearer test-placeholder-key"
    assert captured["body"]["model"] == "llama-3.3-70b-versatile"
    assert captured["body"]["messages"][0]["role"] == "system"
    assert captured["body"]["messages"][1]["content"] == "Verify inv_eu_2026_09."

    assert res.content == "Overcharge EUR 420.00 detected."
    assert res.model == "llama-3.3-70b-versatile"
    assert res.response_id == "chatcmpl_mock_999"
    assert res.input_tokens == 312
    assert res.output_tokens == 44
    assert res.cached_input_tokens == 64
    assert res.finish_reason == "stop"


def test_demo_cli_and_report_builder_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    monkeypatch.delenv("CLAUSECHECK_LLM_BACKEND", raising=False)
    monkeypatch.setattr(
        sys,
        "argv",
        ["clausecheck.demo", "--mode", "both", "--fast", "--out-dir", str(tmp_path)],
    )

    demo_main()

    buggy_trace = tmp_path / "buggy_trace.json"
    fixed_trace = tmp_path / "fixed_trace.json"
    summary_file = tmp_path / "summary.json"

    assert buggy_trace.exists()
    assert fixed_trace.exists()
    assert summary_file.exists()

    summary = json.loads(summary_file.read_text(encoding="utf-8"))
    assert summary["buggy"]["metrics"]["input_tokens"] == 24195
    assert summary["fixed"]["metrics"]["input_tokens"] == 1746
    assert summary["buggy"]["turns"][1]["invoice_overcharge_eur"] == 0.0
    assert summary["fixed"]["turns"][1]["invoice_overcharge_eur"] == 420.0
    assert summary["fixed"]["turns"][1]["invoice_overcharge_usd"] == 453.6
    assert summary["fixed"]["metrics"]["tool_error_spans"] == 1

    out_html = tmp_path / "trace_comparison.html"
    built = build_report(traces_dir=tmp_path, out_file=out_html)
    assert built == out_html
    assert out_html.exists()

    html_text = out_html.read_text(encoding="utf-8")
    parser = _ValidatingHTMLParser()
    parser.feed(html_text)
    assert "html" in parser.tags
    assert "body" in parser.tags
    assert parser.styles >= 1
    assert parser.scripts >= 1

    for expected in (
        "24,195",
        "1,746",
        "92.8%",
        "420.00",
        "453.60",
        "CurrencyRateLookupError",
        "conv_northwind_fixed_001",
        "sandbox",
    ):
        assert expected in html_text, f"Missing '{expected}' in generated HTML report"
