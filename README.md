# ClauseCheck — Contract & Invoice Audit Agent with Sentry Agent Tracing

[![CI](https://github.com/barood-labs/clausecheck-sentry-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/barood-labs/clausecheck-sentry-agent/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)
[![Sentry SDK 3.x](https://img.shields.io/badge/Sentry%20SDK-3.x%20Agent%20Tracing-6C5FC7.svg)](https://docs.sentry.io/platforms/python/tracing/instrumentation/custom-instrumentation/ai-agents-module/)

Built by **Satr Tools** for the [DEV × Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02).

- **Live Interactive Trace Inspector (GitHub Pages):** https://barood-labs.github.io/clausecheck-sentry-agent/
- **Published DEV Challenge Write-up:** https://dev.to/zainalsaadi/my-invoice-audit-agent-missed-a-eu420-overcharge-while-logging-zero-errors-sentry-agent-tracing-5fnk

![ClauseCheck Before vs. After Sentry Agent Tracing Architecture](docs/architecture.svg)

---

## 30-Second Judge Tour

| What to inspect | Where to look |
| --- | --- |
| **Interactive Trace Waterfall, Span Inspector, Conversation Replay & Live Invoice Sandbox** | [Open Live Demo](https://barood-labs.github.io/clausecheck-sentry-agent/) (built directly from `traces/*.json` by `clausecheck/report.py`) |
| **Buggy vs. Fixed Agent Instrumentation** | [`clausecheck/agent.py`](clausecheck/agent.py) (`gen_ai.invoke_agent`, `gen_ai.chat`, `gen_ai.execute_tool`, `set_conversation_id`) |
| **Silent Soft-Error Bug vs. Normalized FX & Guardrail Exception** | [`clausecheck/tools.py`](clausecheck/tools.py) (`verify_invoice_math`, `CurrencyRateLookupError`) |
| **Sentry 3.x Envelope Recorder & Metrics Analyzer** | [`clausecheck/tracing.py`](clausecheck/tracing.py) (`SpanRecorder`, `RecordingTransport`, `summarize_recorded_spans`) |
| **Automated Test Suite & CI Regression Checks** | [`tests/`](tests/) + [`.github/workflows/ci.yml`](.github/workflows/ci.yml) |
| **1-Command Offline Reproduction ($0, no API keys needed)** | `pip install -e ".[dev]" && pytest -v && python -m clausecheck.demo --mode both --fast && python -m clausecheck.report` |

---

## Verified Sentry Agent Tracing Results

ClauseCheck ships with two runnable configurations — `clausecheck-v1-buggy` and `clausecheck-v2-fixed` — auditing a realistic freelance Statement of Work (`sow_northwind_2026`) and multi-currency client invoice (`inv_eu_2026_09`).

| Metric | `clausecheck-v1-buggy` | `clausecheck-v2-fixed` | Delta |
| --- | ---: | ---: | ---: |
| **Input Tokens / Session** | 24,195 | 1,746 | **-92.8%** |
| **Sentry Trace Tokens (3 Sessions, 21 Live Runs)** | 72K | 5.9K | **-91.8%** |
| **Prompt-Cached Input Tokens / Session** | 0 | 255 | **Cache hits active** |
| **Invoice Overcharge Caught** | €0.00 (missed) | **€420.00 ($453.60 @ 1.08 FX)** | **+€420.00 recovered** |
| **`verify_invoice_math` Retry Loop** | 3× silent retries (`status="ok"`) | 1× verified call | **Retry loop eliminated** |
| **Unsupported Currency Guardrail (`inv_bad_currency`)** | 0 error spans (swallowed) | **1 explicit `CurrencyRateLookupError` span / session** (3 across 3 runs) | **Silent failure → explicit alert** |
| **Conversation Threads (3-Turn Audit)** | 3 fragmented (`_t1`, `_t2`, `_t3`) | **1 unified (`conv_northwind_fixed_001`)** | **Full replay restored** |
| **Tools Nested Inside `gen_ai.chat`** | 1 (`load_document`) | **0 (clean siblings)** | **Accurate LLM latency** |

### The 3 Production Agent Bugs Demonstrated & Fixed

1. **Wasted Tokens (Context Bloat):** `buggy` re-injects the full raw ~2,400-token SOW on every turn and tool round-trip (24,195 input tokens/session, zero errors logged). `fixed` indexes clauses once and fetches only targeted sections with prompt caching enabled (1,746 input tokens/session, -92.8%).
2. **Silent Broken Tool Loop:** `buggy` looks up uppercase `"EUR"` in a lowercase-only FX table and swallows the miss as a soft JSON dict with `span.status = "ok"`. The agent retries 3× and falls back to a wrong 1:1 rate, missing a **€420.00 ($453.60 USD)** overcharge (LI-2 rate mismatch +€80, LI-3 unauthorized expedited surcharge +€340). `fixed` normalizes `currency.strip().upper()` and raises `CurrencyRateLookupError` on unsupported currencies so Sentry records `status="error"` and `error.type="CurrencyRateLookupError"`.
3. **Broken Conversations & Misattributed Latency:** `buggy` rotates `gen_ai.conversation.id` every turn and nests `load_document` inside `gen_ai.chat`, inflating reported model latency. `fixed` binds one `set_conversation_id()` + `set_user()` per audit session and keeps `gen_ai.chat` and `gen_ai.execute_tool` as clean siblings under `gen_ai.invoke_agent`.

---

## Quickstart ($0 Offline Mode)

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -v
.venv/bin/python -m clausecheck.demo --mode both --fast
.venv/bin/python -m clausecheck.report
```

This runs the real `sentry-sdk>=3.0.0` GenAI streaming span pipeline offline via `RecordingTransport`, writes `traces/buggy_trace.json`, `traces/fixed_trace.json`, and `traces/summary.json`, and builds the self-contained interactive report at `reports/trace_comparison.html`.

## Sending Real Traces to Sentry Cloud

Create a free Sentry Developer project, export your DSN, and run:

```bash
export SENTRY_DSN="https://<key>@o<org>.ingest.sentry.io/<project>"
.venv/bin/python -m clausecheck.demo --mode both
```

Then inspect **Dashboards → AI Agents** (Overview, Models, Tools), **Traces → AI Spans**, and **Conversations** in Sentry.

## Using a Live LLM (Optional)

ClauseCheck works with any OpenAI-compatible API (OpenAI, Groq free tier, Gemini OpenAI-compat, or local Ollama):

```bash
export CLAUSECHECK_LLM_BACKEND=openai_compatible
export OPENAI_BASE_URL="https://api.groq.com/openai/v1"
export OPENAI_API_KEY="<your-groq-api-key>"
export CLAUSECHECK_MODEL="llama-3.3-70b-versatile"
.venv/bin/python -m clausecheck.demo --mode both
```

## License

MIT — built by **Satr Tools**.
