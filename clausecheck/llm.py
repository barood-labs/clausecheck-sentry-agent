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
    latency_ms: float | None = None
    request_model: str | None = None
    system: str | None = None
    provider_timing: dict[str, Any] | None = None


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


# ---------------------------------------------------------------------------
# Real local LLM backends (Ollama native API + OpenAI-compatible servers such as
# llama.cpp llama-server, LM Studio, vLLM). Standard library only.
# ---------------------------------------------------------------------------

import urllib.error
import uuid


class LLMBackendError(RuntimeError):
    """Raised when a real LLM HTTP backend fails or returns an unusable response."""


def _post_json(url: str, body: dict[str, Any], headers: dict[str, str], timeout: float) -> dict[str, Any]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **headers}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:300]
        except Exception:  # pragma: no cover - best effort
            pass
        raise LLMBackendError(f"LLM HTTP {exc.code} from {url}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise LLMBackendError(f"LLM request to {url} failed: {exc}") from exc
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LLMBackendError(f"LLM response from {url} was not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise LLMBackendError(f"LLM response from {url} was not a JSON object")
    return parsed


def flatten_messages(system_instructions: str, messages: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Convert ClauseCheck's Sentry-style message parts into flat chat messages."""
    out: list[dict[str, str]] = [{"role": "system", "content": system_instructions}]
    for m in messages:
        parts = m.get("parts") or []
        if parts:
            text = "\n".join(str(p.get("content", "")) for p in parts if isinstance(p, dict))
        else:
            text = str(m.get("content", ""))
        role = m.get("role", "user")
        if role == "tool":
            role = "user"
            text = f"[tool result]\n{text}"
        out.append({"role": role, "content": text})
    return out


class OllamaBackend:
    """Real local LLM via the native Ollama HTTP API (POST /api/chat).

    Token counts come straight from the provider's prompt_eval_count / eval_count.
    llama.cpp's llama-server implements the same endpoint and fields.
    """

    is_real = True

    def __init__(
        self,
        model: str | None = None,
        base_url: str | None = None,
        *,
        timeout: float = 600.0,
        max_tokens: int = 256,
        temperature: float = 0.0,
        seed: int = 42,
    ) -> None:
        self.model = model or os.getenv("CLAUSECHECK_MODEL", "qwen2.5:3b")
        self.base_url = (
            base_url or os.getenv("OLLAMA_BASE_URL") or os.getenv("OLLAMA_HOST") or "http://127.0.0.1:11434"
        ).rstrip("/")
        self.provider = "ollama"
        self.system = "ollama"
        self.timeout = timeout
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.seed = seed

    def complete(
        self,
        *,
        system_instructions: str,
        messages: list[dict[str, Any]],
        planned_content: str = "",
        planned_tool_calls: list[dict[str, Any]] | None = None,
        enable_prompt_cache: bool = False,
        simulated_latency_ms: float = 0.0,
        max_tokens: int | None = None,
        json_mode: bool = False,
    ) -> LLMResponse:
        del planned_content, planned_tool_calls, enable_prompt_cache, simulated_latency_ms
        body: dict[str, Any] = {
            "model": self.model,
            "messages": flatten_messages(system_instructions, messages),
            "stream": False,
            "options": {
                "temperature": self.temperature,
                "seed": self.seed,
                "num_predict": int(max_tokens or self.max_tokens),
            },
        }
        if json_mode:
            body["format"] = "json"
        t0 = time.perf_counter()
        data = _post_json(f"{self.base_url}/api/chat", body, {}, self.timeout)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        if "prompt_eval_count" not in data or "eval_count" not in data:
            raise LLMBackendError("Ollama response missing provider token counts (prompt_eval_count/eval_count)")
        msg = data.get("message") or {}
        return LLMResponse(
            content=str(msg.get("content") or ""),
            model=str(data.get("model") or self.model),
            response_id=f"ollama_{data.get('created_at') or uuid.uuid4().hex[:12]}",
            finish_reason=str(data.get("done_reason") or "stop"),
            input_tokens=int(data["prompt_eval_count"]),
            output_tokens=int(data["eval_count"]),
            cached_input_tokens=0,
            tool_calls=msg.get("tool_calls"),
            latency_ms=latency_ms,
            request_model=self.model,
            system="ollama",
            provider_timing={
                k: data[k]
                for k in ("total_duration", "load_duration", "prompt_eval_duration", "eval_duration")
                if k in data
            },
        )


class RealOpenAICompatBackend:
    """Real LLM via an OpenAI-compatible /chat/completions endpoint (llama.cpp, Ollama /v1, LM Studio...)."""

    is_real = True

    def __init__(
        self,
        model: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        timeout: float = 600.0,
        max_tokens: int = 256,
        temperature: float = 0.0,
        seed: int = 42,
    ) -> None:
        self.model = model or os.getenv("CLAUSECHECK_MODEL", "qwen2.5:3b")
        base = (
            base_url or os.getenv("OPENAI_BASE_URL") or os.getenv("OLLAMA_BASE_URL") or "http://127.0.0.1:11434/v1"
        ).rstrip("/")
        if not base.endswith("/v1"):
            base = base + "/v1"
        self.base_url = base
        self.api_key = api_key if api_key is not None else os.getenv("OPENAI_API_KEY", "")
        self.provider = "openai_compat"
        self.system = "openai_compat"
        self.timeout = timeout
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.seed = seed

    def complete(
        self,
        *,
        system_instructions: str,
        messages: list[dict[str, Any]],
        planned_content: str = "",
        planned_tool_calls: list[dict[str, Any]] | None = None,
        enable_prompt_cache: bool = False,
        simulated_latency_ms: float = 0.0,
        max_tokens: int | None = None,
        json_mode: bool = False,
    ) -> LLMResponse:
        del planned_content, planned_tool_calls, enable_prompt_cache, simulated_latency_ms
        body: dict[str, Any] = {
            "model": self.model,
            "messages": flatten_messages(system_instructions, messages),
            "temperature": self.temperature,
            "seed": self.seed,
            "max_tokens": int(max_tokens or self.max_tokens),
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        t0 = time.perf_counter()
        data = _post_json(f"{self.base_url}/chat/completions", body, headers, self.timeout)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        try:
            choice = data["choices"][0]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMBackendError("OpenAI-compatible response missing choices[0]") from exc
        usage = data.get("usage") or {}
        if "prompt_tokens" not in usage or "completion_tokens" not in usage:
            raise LLMBackendError("OpenAI-compatible response missing usage token counts")
        details = usage.get("prompt_tokens_details") or {}
        return LLMResponse(
            content=str((choice.get("message") or {}).get("content") or ""),
            model=str(data.get("model") or self.model),
            response_id=str(data.get("id") or "chatcmpl_live"),
            finish_reason=str(choice.get("finish_reason") or "stop"),
            input_tokens=int(usage["prompt_tokens"]),
            output_tokens=int(usage["completion_tokens"]),
            cached_input_tokens=int(details.get("cached_tokens") or 0),
            latency_ms=latency_ms,
            request_model=self.model,
            system="openai_compat",
            provider_timing=dict(data.get("timings") or {}),
        )


def make_backend(
    provider: str | None = None,
    model: str | None = None,
    *,
    base_url: str | None = None,
    fast: bool = False,
) -> Any:
    """Build an LLM backend. scripted (default) keeps CI deterministic and offline."""
    kind = (provider or os.getenv("CLAUSECHECK_PROVIDER") or "scripted").strip().lower()
    if kind in ("scripted", "deterministic", "local"):
        return DeterministicBackend(model=model or os.getenv("CLAUSECHECK_MODEL", "gpt-4o-mini"), fast=fast)
    if kind == "ollama":
        return OllamaBackend(model=model, base_url=base_url)
    if kind in ("openai-compat", "openai_compat", "openai_compatible"):
        return RealOpenAICompatBackend(model=model, base_url=base_url)
    raise ValueError(f"Unknown provider '{provider}'. Use scripted, ollama, or openai-compat.")


def is_real_backend(backend: Any) -> bool:
    return bool(getattr(backend, "is_real", False))
