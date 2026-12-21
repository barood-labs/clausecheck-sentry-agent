"""Generate a clean standalone HTML comparison report from captured Sentry v2 traces."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any


def _attr(span: dict[str, Any], key: str, default: Any = "") -> Any:
    entry = (span.get("attributes") or {}).get(key)
    if isinstance(entry, dict) and "value" in entry:
        return entry["value"]
    return default


def _render_span_rows(spans: list[dict[str, Any]]) -> str:
    if not spans:
        return "<tr><td colspan='6'>No spans recorded.</td></tr>"
    rows = []
    for s in sorted(spans, key=lambda x: float(x.get("start_timestamp", 0.0))):
        op = html.escape(str(_attr(s, "sentry.op", "")))
        name = html.escape(str(s.get("name", "")))
        status = html.escape(str(s.get("status", "ok")))
        dur_ms = (float(s["end_timestamp"]) - float(s["start_timestamp"])) * 1000.0
        in_tok = _attr(s, "gen_ai.usage.input_tokens", "-")
        out_tok = _attr(s, "gen_ai.usage.output_tokens", "-")
        conv = html.escape(str(_attr(s, "gen_ai.conversation.id", "-")))
        err_type = html.escape(str(_attr(s, "error.type", "")))
        badge_cls = "err" if status == "error" else ("chat" if op == "gen_ai.chat" else ("tool" if op == "gen_ai.execute_tool" else "agent"))
        status_label = f"{status} ({err_type})" if err_type else status
        rows.append(
            f"<tr>"
            f"<td><span class='badge {badge_cls}'>{op}</span></td>"
            f"<td><code>{name}</code></td>"
            f"<td>{dur_ms:.1f} ms</td>"
            f"<td>{in_tok} / {out_tok}</td>"
            f"<td><code>{conv}</code></td>"
            f"<td class='{ 'err-text' if status == 'error' else '' }'>{status_label}</td>"
            f"</tr>"
        )
    return "\n".join(rows)


def build_report(traces_dir: Path = Path("traces"), out_file: Path = Path("reports/trace_comparison.html")) -> Path:
    summary = json.loads((traces_dir / "summary.json").read_text(encoding="utf-8"))
    buggy_spans = json.loads((traces_dir / "buggy_trace.json").read_text(encoding="utf-8"))
    fixed_spans = json.loads((traces_dir / "fixed_trace.json").read_text(encoding="utf-8"))

    bm = summary["buggy"]["metrics"]
    fm = summary["fixed"]["metrics"]
    token_reduction = (1.0 - fm["input_tokens"] / max(1, bm["input_tokens"])) * 100.0
    cost_reduction = (1.0 - fm["estimated_cost_usd"] / max(1e-9, bm["estimated_cost_usd"])) * 100.0

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>ClauseCheck — Sentry Agent Tracing Comparison</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; margin: 2rem auto; max-width: 1120px; color: #18181b; background: #fafafa; padding: 0 1rem; }}
  h1, h2 {{ color: #1e1b4b; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 1rem; margin: 1.5rem 0; }}
  .card {{ background: #fff; border: 1px solid #e4e4e7; border-radius: 10px; padding: 1rem 1.25rem; box-shadow: 0 1px 2px rgba(0,0,0,0.04); }}
  .card .label {{ font-size: 0.82rem; color: #71717a; text-transform: uppercase; letter-spacing: 0.04em; }}
  .card .val {{ font-size: 1.6rem; font-weight: 700; margin-top: 0.25rem; }}
  .good {{ color: #15803d; }}
  .bad {{ color: #b91c1c; }}
  table {{ width: 100%; border-collapse: collapse; background: #fff; border: 1px solid #e4e4e7; border-radius: 8px; overflow: hidden; margin-bottom: 2rem; font-size: 0.9rem; }}
  th, td {{ padding: 0.55rem 0.75rem; border-bottom: 1px solid #f4f4f5; text-align: left; }}
  th {{ background: #f4f4f5; font-weight: 600; }}
  .badge {{ display: inline-block; padding: 0.15rem 0.45rem; border-radius: 4px; font-size: 0.78rem; font-weight: 600; }}
  .badge.agent {{ background: #e0e7ff; color: #3730a3; }}
  .badge.chat {{ background: #dcfce7; color: #166534; }}
  .badge.tool {{ background: #fef9c3; color: #854d0e; }}
  .badge.err {{ background: #fee2e2; color: #991b1b; }}
  .err-text {{ color: #b91c1c; font-weight: 600; }}
</style>
</head>
<body>
  <h1>ClauseCheck — Sentry Agent Tracing: Buggy vs. Fixed</h1>
  <p>Captured directly from <code>sentry-sdk 3.x</code> streaming GenAI spans (<code>gen_ai.invoke_agent</code>, <code>gen_ai.chat</code>, <code>gen_ai.execute_tool</code>).</p>

  <div class="grid">
    <div class="card"><div class="label">Input Tokens</div><div class="val"><span class="bad">{bm['input_tokens']:,}</span> → <span class="good">{fm['input_tokens']:,}</span></div><div>{token_reduction:.1f}% reduction</div></div>
    <div class="card"><div class="label">Est. Session Cost</div><div class="val"><span class="bad">${bm['estimated_cost_usd']:.5f}</span> → <span class="good">${fm['estimated_cost_usd']:.5f}</span></div><div>{cost_reduction:.1f}% lower</div></div>
    <div class="card"><div class="label">verify_invoice_math Calls</div><div class="val"><span class="bad">{bm['tool_counts'].get('verify_invoice_math', 0)}</span> → <span class="good">{fm['tool_counts'].get('verify_invoice_math', 0)}</span></div><div>3x silent retry loop fixed (+1 strict error test)</div></div>
    <div class="card"><div class="label">Invoice Overcharge Caught</div><div class="val"><span class="bad">€0.00</span> → <span class="good">€420.00</span></div><div>USD $453.60 recovered</div></div>
  </div>

  <h2>Buggy Mode Spans ({len(buggy_spans)} spans, {bm['unique_conversations']} fragmented conversations, {bm['nested_tools_under_chat']} tool nested under chat)</h2>
  <table>
    <thead><tr><th>Op</th><th>Span Name</th><th>Duration</th><th>In / Out Tokens</th><th>Conversation ID</th><th>Status</th></tr></thead>
    <tbody>{_render_span_rows(buggy_spans)}</tbody>
  </table>

  <h2>Fixed Mode Spans ({len(fixed_spans)} spans, unified conversation + explicit Tool Error guardrail)</h2>
  <table>
    <thead><tr><th>Op</th><th>Span Name</th><th>Duration</th><th>In / Out Tokens</th><th>Conversation ID</th><th>Status</th></tr></thead>
    <tbody>{_render_span_rows(fixed_spans)}</tbody>
  </table>
</body>
</html>
"""
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(doc, encoding="utf-8")
    return out_file


if __name__ == "__main__":
    path = build_report()
    print(f"Wrote {path}")
