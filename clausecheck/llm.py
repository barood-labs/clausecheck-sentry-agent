"""LLM backends: $0 deterministic local driver + OpenAI-compatible live HTTP backend."""

from __future__ import annotations

import json
import os
import time
import urllib.request
from dataclasses import dataclass
from typing import Any


@dataclass
class LLMResponse:
    content: str
    model: str
    response_id: str
    finish_reason: str
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int = 0
    tool_calls: list[dict[str, Any]] | None = None


def approx_tokens(text: str) -> int:
    """Rough BPE token estimator (~4 chars/token) for deterministic local runs."""
    return max(1, len(text) // 4)


class DeterministicBackend:
    """Zero-cost deterministic backend for offline testing and reproducible demos.

    Computes realistic token counts directly from actual prompt/message sizes so
    context bloat in buggy mode vs. compact indexing in fixed mode produces authentic
    token & cost deltas in Sentry.
    """

    def __init__(self, model: str = "gpt-4o-mini", *, fast: bool = False) -> None:
        self.model = model
        self.provider = "openai"
        self.fast = fast
        self._call_counter = 0

    def complete(
        self,
        *,
        system_instructions: str,
        messages: list[dict[str, Any]],
        planned_content: str,
        planned_tool_calls: list[dict[str, Any]] | None = None,
        enable_prompt_cache: bool = False,
        simulated_latency_ms: float = 180.0,
    ) -> LLMResponse:
        self._call_counter += 1
        if not self.fast and simulated_latency_ms > 0:
            time.sleep(simulated_latency_ms / 1000.0)

        sys_tokens = approx_tokens(system_instructions)
        msg_tokens = approx_tokens(json.dumps(messages, ensure_ascii=False))
        input_tokens = sys_tokens + msg_tokens
        output_tokens = approx_tokens(planned_content) + (
            approx_tokens(json.dumps(planned_tool_calls)) if planned_tool_calls else 0
        )

        # In fixed mode, stable system prompt + compact index prefix hits prompt cache on subsequent calls
        cached = int(sys_tokens * 0.85) if (enable_prompt_cache and self._call_counter > 1) else 0
        finish = "tool_calls" if planned_tool_calls else "stop"

        return LLMResponse(
            content=planned_content,
            model=self.model,
            response_id=f"chatcmpl_local_{self._call_counter:04d}",
            finish_reason=finish,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached,
            tool_calls=planned_tool_calls,
        )


class OpenAICompatibleBackend:
    """Live LLM backend compatible with OpenAI, Groq, Gemini OpenAI-compat, and Ollama."""

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
    ) -> None:
        self.model = model or os.getenv("CLAUSECHECK_MODEL", "gpt-4o-mini")
        self.api_key = api_key or os.getenv("OPENAI_API_KEY", "")
        self.base_url = (base_url or os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.provider = "openai"
        if not self.api_key and "localhost" not in self.base_url and "127.0.0.1" not in self.base_url:
            raise RuntimeError(
                "OPENAI_API_KEY is required when CLAUSECHECK_LLM_BACKEND=openai_compatible"
            )

    def complete(
        self,
        *,
        system_instructions: str,
        messages: list[dict[str, Any]],
        planned_content: str = "",
        planned_tool_calls: list[dict[str, Any]] | None = None,
        enable_prompt_cache: bool = False,
        simulated_latency_ms: float = 0.0,
    ) -> LLMResponse:
        del planned_content, planned_tool_calls, enable_prompt_cache, simulated_latency_ms
        openai_messages = [{"role": "system", "content": system_instructions}]
        for m in messages:
            parts = m.get("parts") or []
            text = " ".join(p.get("content", "") for p in parts if isinstance(p, dict))
            openai_messages.append({"role": m.get("role", "user"), "content": text})

        body = json.dumps({"model": self.model, "messages": openai_messages, "temperature": 0.1}).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        choice = data["choices"][0]
        usage = data.get("usage") or {}
        prompt_details = usage.get("prompt_tokens_details") or {}
        return LLMResponse(
            content=choice["message"].get("content") or "",
            model=data.get("model") or self.model,
            response_id=data.get("id") or "chatcmpl_live",
            finish_reason=choice.get("finish_reason") or "stop",
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            cached_input_tokens=int(prompt_details.get("cached_tokens") or 0),
            tool_calls=None,
        )
