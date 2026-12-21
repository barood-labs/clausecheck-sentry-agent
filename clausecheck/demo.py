"""CLI demo runner: runs ClauseCheck in buggy, fixed, or both modes and exports Sentry traces."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from .agent import ClauseCheckAgent
from .llm import DeterministicBackend, OpenAICompatibleBackend
from .tracing import SpanRecorder, init_sentry, summarize_recorded_spans


def _build_backend(fast: bool) -> DeterministicBackend | OpenAICompatibleBackend:
    backend_kind = os.getenv("CLAUSECHECK_LLM_BACKEND", "deterministic").strip().lower()
    model = os.getenv("CLAUSECHECK_MODEL", "gpt-4o-mini").strip()
    if backend_kind == "openai_compatible":
        return OpenAICompatibleBackend(model=model)
    return DeterministicBackend(model=model, fast=fast)


RELEASES = {"buggy": "clausecheck@0.1.0-buggy", "fixed": "clausecheck@0.2.0-fixed"}


def run_mode(
    mode: str,
    *,
    fast: bool,
    out_dir: Path,
    run_index: int = 1,
    debug: bool = False,
) -> dict[str, Any]:
    recorder = SpanRecorder()
    ctx = init_sentry(
        environment=f"clausecheck-{mode}",
        release=RELEASES[mode],
        recorder=recorder,
        debug=debug,
    )
    agent = ClauseCheckAgent(mode=mode, backend=_build_backend(fast), fast=fast)
    session = agent.run_audit_session(session_id=f"conv_northwind_{mode}_{run_index:03d}")

    summary: dict[str, Any] = {
        "mode": mode,
        "live_sentry": ctx["live_mode"],
        "session_id": session.session_id,
        "turns": [
            {
                "turn_id": t.turn_id,
                "conversation_id": t.conversation_id,
                "tool_calls": t.tool_calls_executed,
                "invoice_overcharge_eur": t.invoice_overcharge_eur,
                "invoice_overcharge_usd": t.invoice_overcharge_usd,
                "response": t.response,
            }
            for t in session.turns
        ],
        "bad_currency_error_caught": session.bad_currency_error_caught,
    }

    if not ctx["live_mode"]:
        trace_path = out_dir / f"{mode}_trace.json"
        trace_path.write_text(json.dumps(recorder.spans, indent=2), encoding="utf-8")
        summary["metrics"] = summarize_recorded_spans(recorder.spans)
        summary["trace_file"] = str(trace_path)

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ClauseCheck Sentry Agent Tracing demo.")
    parser.add_argument("--mode", choices=["buggy", "fixed", "both"], default="both")
    parser.add_argument("--fast", action="store_true", help="Skip simulated latency sleeps.")
    parser.add_argument("--out-dir", default="traces", help="Output directory for captured local traces.")
    parser.add_argument("--runs", type=int, default=1, help="Number of audit sessions to run per mode.")
    parser.add_argument("--run-start", type=int, default=1, help="First run index (for distinct conversation IDs).")
    parser.add_argument("--debug", action="store_true", help="Enable sentry-sdk debug logging.")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    modes = ["buggy", "fixed"] if args.mode == "both" else [args.mode]
    results: dict[str, Any] = {}
    for m in modes:
        runs = [
            run_mode(m, fast=args.fast, out_dir=out_dir, run_index=i, debug=args.debug)
            for i in range(args.run_start, args.run_start + max(1, args.runs))
        ]
        results[m] = runs[-1]
        results[m]["runs"] = [r["session_id"] for r in runs]
        results[m]["release"] = RELEASES[m]

    summary_path = out_dir / "summary.json"
    summary_path.write_text(json.dumps(results, indent=2), encoding="utf-8")

    print("\n=== ClauseCheck Sentry Agent Tracing Summary ===")
    for m, data in results.items():
        print(f"\n[{m.upper()}] live_sentry={data['live_sentry']}")
        if "metrics" in data:
            met = data["metrics"]
            print(
                f"  spans={met['total_spans']} (invoke={met['invoke_agent_spans']}, "
                f"chat={met['chat_spans']}, tool={met['tool_spans']}, tool_errors={met['tool_error_spans']})"
            )
            print(
                f"  tokens: input={met['input_tokens']} (cached={met['cached_input_tokens']}), "
                f"output={met['output_tokens']}, total={met['total_tokens']}, est_cost=${met['estimated_cost_usd']:.6f}"
            )
            print(
                f"  conversations={met['unique_conversations']} ({met['conversation_ids']}), "
                f"nested_tools_under_chat={met['nested_tools_under_chat']}"
            )
            print(
                f"  latency_ms: agent={met['agent_latency_ms']}, chat={met['chat_latency_ms']}, tool={met['tool_latency_ms']}"
            )
        t2 = data["turns"][1]
        print(
            f"  invoice_audit: overcharge_eur={t2['invoice_overcharge_eur']}, "
            f"overcharge_usd={t2['invoice_overcharge_usd']}"
        )

    if "buggy" in results and "fixed" in results and "metrics" in results["buggy"]:
        b = results["buggy"]["metrics"]
        f = results["fixed"]["metrics"]
        tok_drop = (1.0 - f["input_tokens"] / max(1, b["input_tokens"])) * 100.0
        cost_drop = (1.0 - f["estimated_cost_usd"] / max(1e-9, b["estimated_cost_usd"])) * 100.0
        print(f"\n>>> DELTA (Buggy -> Fixed): Input tokens {tok_drop:.1f}% lower, Est. cost {cost_drop:.1f}% lower <<<")


if __name__ == "__main__":
    main()
