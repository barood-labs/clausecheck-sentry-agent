"""Render the 'Real LLM vs. Scripted' telemetry panel from measured real-LLM run reports."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

PANEL_START = "<!-- REAL_LLM_PANEL_START -->"
PANEL_END = "<!-- REAL_LLM_PANEL_END -->"


def _e(v: Any) -> str:
    return html.escape(str(v))


def _fmt_ms(v: Any) -> str:
    return "n/a" if v is None else f"{float(v):,.0f} ms"


def render_real_llm_panel(traces_dir: Path = Path("traces")) -> str:
    g_path = traces_dir / "real_llm_gauntlet_results.json"
    h_path = traces_dir / "real_llm_hero_results.json"
    if not g_path.exists():
        return ""
    g = json.loads(g_path.read_text(encoding="utf-8"))
    h = json.loads(h_path.read_text(encoding="utf-8")) if h_path.exists() else {}
    gb, gf = g["modes"].get("buggy", {}), g["modes"].get("fixed", {})
    model = g.get("llm_model", "")
    provider = g.get("llm_provider", "")
    runtime = g.get("runtime_note") or ""

    rows = []
    fixed_by_id = {r["mutation_id"]: r for r in gf.get("results", [])}
    for rb in gb.get("results", []):
        rf = fixed_by_id.get(rb["mutation_id"], {})

        def badge(ok: bool) -> str:
            return f'<span class="{"good" if ok else "bad"}">{"CAUGHT" if ok else "MISSED"}</span>'

        rows.append(
            "<tr>"
            f"<td><code>{_e(rb['mutation_id'])}</code></td>"
            f"<td>{_e(rb['language'].upper())}</td>"
            f"<td>{badge(rb['caught'])}</td>"
            f"<td>{badge(rf.get('model_caught', False))}</td>"
            f"<td>{badge(rf.get('caught', False))}</td>"
            f"<td>{rb['llm']['input_tokens']:,} / {rb['llm']['output_tokens']:,}</td>"
            f"<td>{_fmt_ms(rb['llm']['latency_ms'])}</td>"
            f"<td>{rf.get('llm', {}).get('input_tokens', 0):,} / {rf.get('llm', {}).get('output_tokens', 0):,}</td>"
            f"<td>{_fmt_ms(rf.get('llm', {}).get('latency_ms'))}</td>"
            f"<td><code>{_e(rb['trace_id'])}</code></td>"
            f"<td><code>{_e(rf.get('trace_id', ''))}</code></td>"
            "</tr>"
        )

    hero_html = ""
    if h:
        parts = []
        for mode in ("buggy", "fixed"):
            d = h.get(mode, {})
            lm = d.get("llm")
            if not lm:
                continue
            t2 = d["turns"][1]
            parts.append(
                f"<div class=\"kpi\"><div class=\"kpi-label\">Hero audit · {_e(mode)}</div>"
                f"<div class=\"kpi-val\">{lm['input_tokens']:,} in / {lm['output_tokens']:,} out</div>"
                f"<div class=\"kpi-sub\">{lm['calls']} real LLM calls · LLM time {_fmt_ms(lm['total_llm_latency_ms'])} · "
                f"reported overcharge EUR {_e(t2['invoice_overcharge_eur'])}</div>"
                f"<div class=\"kpi-sub\">trace <code>{_e(', '.join(lm['trace_ids']))}</code></div></div>"
            )
        hero_html = '<div class="kpi-grid">' + "".join(parts) + "</div>"

    return f"""{PANEL_START}
    <section id="real-llm-panel" style="margin:0 0 22px;padding:18px;border:1px solid var(--border-strong);border-radius:14px;background:var(--card)">
      <div class="brand-row">
        <span class="brand-pill green">Real open-weight LLM · $0 local</span>
        <span class="brand-pill">{_e(model)} via {_e(provider)}</span>
      </div>
      <h2 style="margin:6px 0 4px;font-size:20px">Real LLM vs. Scripted driver</h2>
      <p class="subtitle">{_e(runtime)} Every token count below is reported by the model server itself
      (Ollama <code>prompt_eval_count</code>/<code>eval_count</code>); latencies are measured wall-clock per HTTP call.
      The scripted driver stays the default for fast deterministic CI.</p>
      <div style="display:flex;gap:8px;margin:10px 0">
        <button class="btn-link" type="button" data-rl-view="real">Real LLM run</button>
        <button class="btn-link" type="button" data-rl-view="scripted">Scripted driver</button>
      </div>
      <div data-rl-pane="real">
        {hero_html}
        <div class="kpi-grid">
          <div class="kpi"><div class="kpi-label">Gauntlet v1-buggy (real LLM decides)</div><div class="kpi-val bad">{_e(gb.get('score', ''))}</div>
            <div class="kpi-sub">{gb.get('input_tokens', 0):,} in / {gb.get('output_tokens', 0):,} out tokens · avg {_fmt_ms(gb.get('avg_latency_ms'))}</div></div>
          <div class="kpi"><div class="kpi-label">Gauntlet v2-fixed (real LLM + guardrails)</div><div class="kpi-val good">{_e(gf.get('score', ''))}</div>
            <div class="kpi-sub">{gf.get('input_tokens', 0):,} in / {gf.get('output_tokens', 0):,} out tokens · avg {_fmt_ms(gf.get('avg_latency_ms'))}</div></div>
          <div class="kpi"><div class="kpi-label">Real LLM alone inside v2 (before guardrails)</div><div class="kpi-val">{_e(gf.get('model_alone_score', ''))}</div>
            <div class="kpi-sub">How often the raw model verdict alone met ground truth</div></div>
        </div>
        <div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;font-size:12.5px">
          <thead><tr><th>Attack</th><th>Lang</th><th>v1 verdict</th><th>v2 model alone</th><th>v2 final</th>
          <th>v1 tok in/out</th><th>v1 latency</th><th>v2 tok in/out</th><th>v2 latency</th><th>v1 Sentry trace</th><th>v2 Sentry trace</th></tr></thead>
          <tbody>{''.join(rows)}</tbody>
        </table></div>
      </div>
      <div data-rl-pane="scripted" hidden>
        <p class="subtitle">Scripted deterministic driver (default, CI): Agent Gauntlet scores
        <b>v1-buggy 0/12</b> vs <b>v2-fixed 12/12</b>; token counts are estimated from prompt sizes (~4 chars/token)
        and latencies are simulated. See the KPI strip and Agent Gauntlet tab below.</p>
      </div>
      <pre style="white-space:pre-wrap;font-size:12px;background:var(--bg-elev);padding:10px;border-radius:8px"><code># Reproduce with a real $0 local model (llama.cpp llama-server shown; Ollama works the same)
llama-server -m qwen2.5-3b-instruct-q4_k_m.gguf --alias qwen2.5:3b -c 8192 --port 11434
python -m clausecheck.demo --provider ollama --model qwen2.5:3b --mode both --out-dir traces
python -m clausecheck.gauntlet --provider ollama --model qwen2.5:3b --mode both --out-dir traces
python -m clausecheck.report</code></pre>
    </section>
    <script>
    (function () {{
      var btns = document.querySelectorAll('[data-rl-view]');
      btns.forEach(function (b) {{
        b.addEventListener('click', function () {{
          var v = b.getAttribute('data-rl-view');
          document.querySelectorAll('[data-rl-pane]').forEach(function (p) {{
            p.hidden = p.getAttribute('data-rl-pane') !== v;
          }});
        }});
      }});
    }})();
    </script>
    <style>
      #real-llm-panel th, #real-llm-panel td {{ padding: 6px 8px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: top; }}
      #real-llm-panel .kpi-sub {{ font-size: 12px; color: var(--muted); }}
    </style>
{PANEL_END}
"""


def inject_real_llm_panel(doc: str, traces_dir: Path = Path("traces")) -> str:
    if PANEL_START in doc:
        pre, rest = doc.split(PANEL_START, 1)
        _, post = rest.split(PANEL_END, 1)
        doc = pre + post.lstrip("\n")
    panel = render_real_llm_panel(traces_dir)
    if not panel:
        return doc
    marker = '<section class="kpi-grid" id="kpi-strip">'
    if marker not in doc:
        return doc
    return doc.replace(marker, panel + "\n    " + marker, 1)
