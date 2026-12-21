# ClauseCheck — Contract & Invoice Audit Agent with Sentry Agent Tracing

Built by **Satr Tools** for the [DEV × Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02).

ClauseCheck is a multi-turn AI agent that audits freelance Statements of Work (SOWs) and multi-currency client invoices against a freelancer's baseline policy (payment terms, kill-fee, IP transfer timing, hourly rate caps, and currency conversion accuracy).

It ships with two runnable agent configurations — `buggy` and `fixed` — so you can send both to **Sentry Agent Tracing** (`sentry-sdk>=3.0.0`) and compare them side-by-side in **Dashboards → AI Agents**, **AI Spans**, and **Conversations**:

1. **Wasted Tokens (Context Bloat):** `buggy` re-injects the full raw contract on every turn and tool round-trip (~4.4× higher input tokens, zero errors logged). `fixed` indexes clauses once and passes compact structured references + prompt-cacheable prefix.
2. **Silent Broken Tool Loop:** `buggy` swallows a case-sensitive `EUR` exchange-rate failure inside `verify_invoice_math`, returning a soft JSON string with `status="ok"`. The agent retries 3 times and falls back to a wrong 1:1 rate, missing a €420 overcharge. `fixed` normalizes currency codes, validates live/table rates, and marks genuine tool failures with `span.status = "error"` and `error.type`.
3. **Broken Conversations & Misattributed Latency:** `buggy` rotates `gen_ai.conversation.id` every turn and nests `execute_tool` inside `gen_ai.chat`, inflating reported model latency. `fixed` binds one `set_conversation_id()` + `set_user()` per audit session and keeps `gen_ai.chat` and `gen_ai.execute_tool` as clean siblings under `gen_ai.invoke_agent`.

## Quickstart ($0 Offline Mode)

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -v
.venv/bin/python -m clausecheck.demo --mode both --fast
.venv/bin/python -m clausecheck.report
```

This captures real Sentry v2 streaming span envelopes into `traces/buggy_trace.json` and `traces/fixed_trace.json` and generates an interactive comparison report at `reports/trace_comparison.html`.

## Sending Real Traces to Sentry Cloud

Create a free Sentry Developer project, copy your DSN into `.env` (or export `SENTRY_DSN`), and run:

```bash
export SENTRY_DSN="https://<key>@o<org>.ingest.sentry.io/<project>"
.venv/bin/python -m clausecheck.demo --mode both
```

Then open **Dashboards → AI Agents** (Overview, Models, Tools), **Traces → AI Spans**, and **Conversations** in Sentry.

## Using a Live LLM (Optional)

ClauseCheck works with any OpenAI-compatible API (OpenAI, Groq free tier, Gemini OpenAI-compat, or local Ollama):

```bash
export CLAUSECHECK_LLM_BACKEND=openai_compatible
export OPENAI_BASE_URL="https://api.groq.com/openai/v1"
export OPENAI_API_KEY="<your-groq-api-key>"
export CLAUSECHECK_MODEL="llama-3.3-70b-versatile"
.venv/bin/python -m clausecheck.demo --mode both
```

## Links

- **Source (MIT):** https://github.com/barood-labs/clausecheck-sentry-agent
- **Live interactive trace comparison (GitHub Pages):** https://barood-labs.github.io/clausecheck-sentry-agent/

## Notes on the model backend

The default `deterministic` backend is a local, $0 driver that scripts the agent's decisions so the buggy and fixed runs are reproducible. It estimates token counts from the actual prompt and message sizes (~4 chars/token), records them on real `sentry-sdk` `gen_ai.chat` spans, and simulates model latency with short sleeps. Set `CLAUSECHECK_LLM_BACKEND=openai_compatible` to run against a live OpenAI-compatible model instead.

## License

MIT © 2026 Satr Tools. See [LICENSE](LICENSE).
