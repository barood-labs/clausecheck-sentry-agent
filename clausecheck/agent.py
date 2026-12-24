"""ClauseCheck multi-turn contract & invoice audit agent (buggy vs. fixed)."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import sentry_sdk
import sentry_sdk.ai

from .llm import DeterministicBackend, LLMResponse, OpenAICompatibleBackend, is_real_backend
from .tools import (
    TOOL_DEFINITIONS,
    draft_redline,
    extract_clauses,
    load_document,
    lookup_policy,
    verify_invoice_math,
)

SYSTEM_INSTRUCTIONS = (
    "You are ClauseCheck by Satr Tools, a freelance contract and invoice audit agent. "
    "Inspect SOW clauses against freelancer baseline policy, verify multi-currency invoice math "
    "against contracted rates, flag unauthorized fees, and draft crisp redlines."
)

AUDIT_TURNS: list[dict[str, str]] = [
    {
        "turn_id": "turn_1_policy_audit",
        "prompt": "Audit sow_northwind_2026 against my freelancer policy for payment terms, IP transfer, and kill fee.",
    },
    {
        "turn_id": "turn_2_invoice_verify",
        "prompt": "Verify invoice inv_eu_2026_09 against sow_northwind_2026 and report any overcharge in EUR and USD.",
    },
    {
        "turn_id": "turn_3_draft_redlines",
        "prompt": "Draft redlines for the three high-risk clauses in sow_northwind_2026.",
    },
]


@dataclass
class TurnOutcome:
    turn_id: str
    prompt: str
    response: str
    conversation_id: str
    tool_calls_executed: list[str] = field(default_factory=list)
    invoice_overcharge_eur: float | None = None
    invoice_overcharge_usd: float | None = None


@dataclass
class SessionOutcome:
    mode: str
    agent_name: str
    session_id: str
    turns: list[TurnOutcome] = field(default_factory=list)
    bad_currency_error_caught: bool = False


class ClauseCheckAgent:
    """Multi-turn audit agent instrumented with Sentry 3.x Agent Tracing."""

    def __init__(
        self,
        *,
        mode: str = "fixed",
        backend: DeterministicBackend | OpenAICompatibleBackend | None = None,
        fast: bool = False,
        user_id: str = "user_satr_freelancer",
        username: str = "zainalsaadi",
    ) -> None:
        if mode not in ("buggy", "fixed"):
            raise ValueError("mode must be 'buggy' or 'fixed'")
        self.mode = mode
        self.agent_name = "clausecheck-v1-buggy" if mode == "buggy" else "clausecheck-v2-fixed"
        self.pipeline_name = "contract-invoice-audit"
        self.fast = fast
        self.backend = backend or DeterministicBackend(model="gpt-4o-mini", fast=fast)
        self.user_id = user_id
        self.username = username
        self.real_llm = is_real_backend(self.backend)
        # Every LLM call made during a session (real provider usage/latency + Sentry trace id).
        self.llm_calls: list[dict[str, Any]] = []
        self._tool_desc_map = {t["name"]: t["description"] for t in TOOL_DEFINITIONS}

    def _run_tool(self, tool_name: str, args: dict[str, Any]) -> Any:
        """Execute a tool inside a gen_ai.execute_tool span."""
        with sentry_sdk.start_span(
            name=f"execute_tool {tool_name}",
            attributes={
                "sentry.op": "gen_ai.execute_tool",
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.agent.name": self.agent_name,
                "gen_ai.pipeline.name": self.pipeline_name,
                "gen_ai.tool.name": tool_name,
                "gen_ai.tool.description": self._tool_desc_map.get(tool_name, tool_name),
                "gen_ai.tool.call.arguments": json.dumps(args),
            },
        ) as span:
            if not self.fast:
                time.sleep(0.06 if tool_name != "verify_invoice_math" else 0.14)
            try:
                if tool_name == "load_document":
                    result = load_document(**args)
                elif tool_name == "extract_clauses":
                    result = extract_clauses(**args)
                elif tool_name == "lookup_policy":
                    result = lookup_policy(**args)
                elif tool_name == "verify_invoice_math":
                    result = verify_invoice_math(args["invoice_id"], buggy=(self.mode == "buggy"))
                elif tool_name == "draft_redline":
                    result = draft_redline(**args)
                else:
                    raise ValueError(f"Unknown tool: {tool_name}")

                span.set_attribute("gen_ai.tool.call.result", json.dumps(result))
                return result
            except Exception as exc:
                span.status = "error"
                span.set_attribute("sentry.status.message", repr(exc))
                span.set_attribute("error.type", type(exc).__name__)
                raise

    def _run_chat(
        self,
        *,
        messages: list[dict[str, Any]],
        planned_content: str,
        planned_tool_calls: list[dict[str, Any]] | None = None,
        simulated_latency_ms: float = 160.0,
        nested_tool_callback: Any | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Execute an LLM request inside a gen_ai.chat span."""
        extra_kwargs: dict[str, Any] = {}
        if self.real_llm:
            messages = [
                *messages,
                {
                    "role": "user",
                    "parts": [
                        {
                            "type": "text",
                            "content": (
                                "Using only the contract, policy, and tool results above, answer the latest "
                                "user request as the ClauseCheck auditor in at most 4 sentences. State any "
                                "overcharge amounts in EUR exactly as computed by the tools."
                            ),
                        }
                    ],
                },
            ]
            if max_tokens is not None:
                extra_kwargs["max_tokens"] = max_tokens
        with sentry_sdk.start_span(
            name=f"chat {self.backend.model}",
            attributes={
                "sentry.op": "gen_ai.chat",
                "gen_ai.operation.name": "chat",
                "gen_ai.request.model": self.backend.model,
                "gen_ai.provider.name": self.backend.provider,
                "gen_ai.agent.name": self.agent_name,
                "gen_ai.pipeline.name": self.pipeline_name,
                "gen_ai.system_instructions": SYSTEM_INSTRUCTIONS,
                "gen_ai.tool.definitions": json.dumps(TOOL_DEFINITIONS),
                "gen_ai.input.messages": json.dumps(messages),
            },
        ) as span:
            resp = self.backend.complete(
                system_instructions=SYSTEM_INSTRUCTIONS,
                messages=messages,
                planned_content=planned_content,
                planned_tool_calls=planned_tool_calls,
                enable_prompt_cache=(self.mode == "fixed"),
                simulated_latency_ms=simulated_latency_ms,
                **extra_kwargs,
            )

            # BUG in buggy mode: accidentally runs tool inside the gen_ai.chat span,
            # inflating reported LLM latency with tool execution time.
            if nested_tool_callback is not None:
                nested_tool_callback()

            span.set_attribute("gen_ai.response.model", resp.model)
            span.set_attribute("gen_ai.response.id", resp.response_id)
            span.set_attribute(
                "gen_ai.output.messages",
                json.dumps(
                    [{"role": "assistant", "parts": [{"type": "text", "content": resp.content}]}]
                ),
            )
            span.set_attribute("gen_ai.response.finish_reasons", json.dumps([resp.finish_reason]))
            span.set_attribute("gen_ai.usage.input_tokens", resp.input_tokens)
            span.set_attribute("gen_ai.usage.output_tokens", resp.output_tokens)
            if resp.cached_input_tokens > 0:
                span.set_attribute("gen_ai.usage.cache_read.input_tokens", resp.cached_input_tokens)
            if self.real_llm:
                span.set_attribute("gen_ai.system", resp.system or self.backend.provider)
                span.set_attribute("gen_ai.provider.name", self.backend.provider)
                span.set_attribute("clausecheck.llm.real", True)
                span.set_attribute("clausecheck.llm.token_source", "provider_reported")
                if resp.latency_ms is not None:
                    span.set_attribute("clausecheck.llm.latency_ms", round(resp.latency_ms, 3))
                self.llm_calls.append(
                    {
                        "trace_id": span.trace_id,
                        "span_id": span.span_id,
                        "request_model": resp.request_model or self.backend.model,
                        "response_model": resp.model,
                        "input_tokens": resp.input_tokens,
                        "output_tokens": resp.output_tokens,
                        "latency_ms": round(resp.latency_ms, 3) if resp.latency_ms is not None else None,
                        "finish_reason": resp.finish_reason,
                        "response_excerpt": resp.content[:400],
                    }
                )
            return resp

    def run_audit_session(
        self,
        session_id: str | None = None,
        *,
        include_bad_currency_check: bool = True,
    ) -> SessionOutcome:
        """Run the full 3-turn contract & invoice audit session."""
        base_session_id = session_id or f"conv_clausecheck_{self.mode}_{uuid.uuid4().hex[:8]}"
        sentry_sdk.set_user({"id": self.user_id, "username": self.username})

        outcome = SessionOutcome(
            mode=self.mode,
            agent_name=self.agent_name,
            session_id=base_session_id,
        )

        # Conversation history carried across turns
        history: list[dict[str, Any]] = []
        raw_full_contract_cache: str = ""

        for idx, turn in enumerate(AUDIT_TURNS, start=1):
            turn_id = turn["turn_id"]
            prompt = turn["prompt"]

            # BUG 3 in buggy mode: generates a brand-new conversation ID on every turn,
            # shattering Sentry's Conversations replay into 3 disconnected threads.
            conv_id = f"{base_session_id}_t{idx}" if self.mode == "buggy" else base_session_id
            sentry_sdk.ai.set_conversation_id(conv_id)

            user_msg = {"role": "user", "parts": [{"type": "text", "content": prompt}]}
            turn_tools: list[str] = []
            invoice_overcharge_eur: float | None = None
            invoice_overcharge_usd: float | None = None

            with sentry_sdk.start_span(
                name=f"invoke_agent {self.agent_name}",
                attributes={
                    "sentry.op": "gen_ai.invoke_agent",
                    "gen_ai.operation.name": "invoke_agent",
                    "gen_ai.agent.name": self.agent_name,
                    "gen_ai.pipeline.name": self.pipeline_name,
                    "gen_ai.input.messages": json.dumps([user_msg]),
                },
            ) as agent_span:
                if turn_id == "turn_1_policy_audit":
                    messages = [*history, user_msg]
                    if self.mode == "buggy":
                        # BUG 1: loads full raw contract (~1,800 words) and stuffs it into every subsequent prompt
                        doc_holder: dict[str, Any] = {}

                        def _nested_load() -> None:
                            doc_holder["doc"] = self._run_tool(
                                "load_document", {"doc_id": "sow_northwind_2026", "compact": False}
                            )
                            turn_tools.append("load_document")

                        # BUG 3: nests tool execution inside gen_ai.chat span
                        self._run_chat(
                            messages=messages,
                            planned_content="Loading full SOW document sow_northwind_2026.",
                            planned_tool_calls=[{"name": "load_document", "args": {"doc_id": "sow_northwind_2026", "compact": False}}],
                            simulated_latency_ms=220.0,
                            nested_tool_callback=_nested_load,
                        )
                        raw_full_contract_cache = doc_holder["doc"]["full_text"]
                        messages.append(
                            {
                                "role": "tool",
                                "parts": [{"type": "text", "content": raw_full_contract_cache}],
                            }
                        )
                        for rule_key in ("payment_terms", "ip_transfer", "kill_fee"):
                            pol = self._run_tool("lookup_policy", {"rule_key": rule_key})
                            turn_tools.append("lookup_policy")
                            messages.append(
                                {"role": "tool", "parts": [{"type": "text", "content": json.dumps(pol)}]}
                            )
                        final_text = (
                            "Found 3 high-risk policy violations in sow_northwind_2026: "
                            "(1) Clause 3.2 Net-60 exceeds Net-30 max; "
                            "(2) Clause 4.1 transfers IP upon creation before payment; "
                            "(3) Clause 5.2 allows 3-day termination with 0% kill fee (policy requires >=25%)."
                        )
                        self._run_chat(
                            messages=messages,
                            planned_content=final_text,
                            simulated_latency_ms=310.0,
                        )
                        history = [*messages, {"role": "assistant", "parts": [{"type": "text", "content": final_text}]}]
                    else:
                        # FIXED: compact index + targeted clause extraction + clean sibling spans
                        self._run_chat(
                            messages=messages,
                            planned_content="Fetching compact index and target clauses for sow_northwind_2026.",
                            planned_tool_calls=[{"name": "load_document", "args": {"doc_id": "sow_northwind_2026", "compact": True}}],
                            simulated_latency_ms=130.0,
                        )
                        idx_doc = self._run_tool(
                            "load_document", {"doc_id": "sow_northwind_2026", "compact": True}
                        )
                        turn_tools.append("load_document")
                        compact_context = [json.dumps(idx_doc)]
                        for sec in ("payment_terms", "ip_transfer", "kill_fee"):
                            clause = self._run_tool(
                                "extract_clauses", {"doc_id": "sow_northwind_2026", "section": sec}
                            )
                            pol = self._run_tool("lookup_policy", {"rule_key": sec})
                            turn_tools.extend(["extract_clauses", "lookup_policy"])
                            compact_context.append(
                                json.dumps({"clause": clause["clause_id"], "summary": clause["summary"], "policy": pol["rule"]})
                            )
                        messages_with_ctx = [
                            *messages,
                            {"role": "tool", "parts": [{"type": "text", "content": " | ".join(compact_context)}]},
                        ]
                        final_text = (
                            "Found 3 high-risk policy violations in sow_northwind_2026: "
                            "(1) Clause 3.2 Net-60 exceeds Net-30 max; "
                            "(2) Clause 4.1 transfers IP upon creation before payment; "
                            "(3) Clause 5.2 allows 3-day termination with 0% kill fee (policy requires >=25%)."
                        )
                        self._run_chat(
                            messages=messages_with_ctx,
                            planned_content=final_text,
                            simulated_latency_ms=150.0,
                        )
                        history = [
                            user_msg,
                            {"role": "assistant", "parts": [{"type": "text", "content": final_text}]},
                        ]

                elif turn_id == "turn_2_invoice_verify":
                    messages = [*history, user_msg]
                    if self.mode == "buggy":
                        # Re-dumps the raw contract again (context bloat)
                        messages.append(
                            {"role": "tool", "parts": [{"type": "text", "content": raw_full_contract_cache}]}
                        )
                        # BUG 2: silent broken tool call -> 3 retries -> wrong 1:1 fallback
                        for attempt in range(1, 4):
                            self._run_chat(
                                messages=messages,
                                planned_content=f"Calling verify_invoice_math (attempt {attempt}).",
                                planned_tool_calls=[{"name": "verify_invoice_math", "args": {"invoice_id": "inv_eu_2026_09"}}],
                                simulated_latency_ms=260.0,
                            )
                            res = self._run_tool("verify_invoice_math", {"invoice_id": "inv_eu_2026_09"})
                            turn_tools.append("verify_invoice_math")
                            messages.append(
                                {"role": "tool", "parts": [{"type": "text", "content": json.dumps(res)}]}
                            )
                        # Hallucinates fallback after 3 failed soft-error calls
                        invoice_overcharge_eur = 0.0
                        invoice_overcharge_usd = 0.0
                        final_text = (
                            "FX rate lookup for EUR returned rate_unavailable after 3 retries. "
                            "Assuming 1:1 conversion and reported total of 2,700.00 appears consistent (overcharge: 0.00)."
                        )
                        self._run_chat(
                            messages=messages,
                            planned_content=final_text,
                            simulated_latency_ms=290.0,
                        )
                        history = [*messages, {"role": "assistant", "parts": [{"type": "text", "content": final_text}]}]
                    else:
                        # FIXED: single clean verify_invoice_math call, accurate EUR->USD & overcharge detection
                        self._run_chat(
                            messages=messages,
                            planned_content="Verifying inv_eu_2026_09 against sow_northwind_2026 rate and FX table.",
                            planned_tool_calls=[{"name": "verify_invoice_math", "args": {"invoice_id": "inv_eu_2026_09"}}],
                            simulated_latency_ms=125.0,
                        )
                        res = self._run_tool("verify_invoice_math", {"invoice_id": "inv_eu_2026_09"})
                        turn_tools.append("verify_invoice_math")
                        invoice_overcharge_eur = float(res["overcharge_eur"])
                        invoice_overcharge_usd = float(res["overcharge_usd"])
                        final_text = (
                            f"Invoice inv_eu_2026_09 overcharges by EUR {invoice_overcharge_eur:.2f} "
                            f"(USD {invoice_overcharge_usd:.2f} at 1.08 FX): "
                            "LI-2 billed EUR 115/hr instead of EUR 95/hr (+EUR 80.00) and "
                            "LI-3 added an unauthorized EUR 340.00 expedited surcharge. "
                            f"Correct total: EUR {res['expected_total_eur']:.2f} (USD {res['expected_total_usd']:.2f})."
                        )
                        self._run_chat(
                            messages=[
                                *messages,
                                {"role": "tool", "parts": [{"type": "text", "content": json.dumps(res)}]},
                            ],
                            planned_content=final_text,
                            simulated_latency_ms=140.0,
                        )
                        history = [
                            *history,
                            user_msg,
                            {"role": "assistant", "parts": [{"type": "text", "content": final_text}]},
                        ]

                else:  # turn_3_draft_redlines
                    messages = [*history, user_msg]
                    redlines_plan = [
                        ("3.2", "All undisputed invoices shall be payable within thirty (30) calendar days ('Net-30'), with 1.5% monthly interest on overdue balances."),
                        ("4.1", "Deliverables shall transfer to Client solely upon receipt of full final payment; Contractor retains all pre-existing tools and utilities."),
                        ("5.2", "Client may terminate for convenience upon 14 days' written notice and payment of all hours worked plus a 25% kill fee on remaining SOW value."),
                    ]
                    if self.mode == "buggy":
                        messages.append(
                            {"role": "tool", "parts": [{"type": "text", "content": raw_full_contract_cache}]}
                        )
                        self._run_chat(
                            messages=messages,
                            planned_content="Drafting redlines for clauses 3.2, 4.1, and 5.2.",
                            simulated_latency_ms=340.0,
                        )
                        for cid, proposed in redlines_plan:
                            rl = self._run_tool(
                                "draft_redline",
                                {"doc_id": "sow_northwind_2026", "clause_id": cid, "proposed_text": proposed},
                            )
                            turn_tools.append("draft_redline")
                            messages.append({"role": "tool", "parts": [{"type": "text", "content": json.dumps(rl)}]})
                        final_text = "Drafted redlines for Clauses 3.2 (Net-30), 4.1 (IP on full payment), and 5.2 (25% kill fee)."
                        self._run_chat(
                            messages=messages,
                            planned_content=final_text,
                            simulated_latency_ms=360.0,
                        )
                    else:
                        self._run_chat(
                            messages=messages,
                            planned_content="Drafting structured redlines for Clauses 3.2, 4.1, and 5.2.",
                            simulated_latency_ms=130.0,
                        )
                        redline_summaries = []
                        for cid, proposed in redlines_plan:
                            rl = self._run_tool(
                                "draft_redline",
                                {"doc_id": "sow_northwind_2026", "clause_id": cid, "proposed_text": proposed},
                            )
                            turn_tools.append("draft_redline")
                            redline_summaries.append({"clause_id": cid, "status": rl["status"]})
                        final_text = "Drafted redlines for Clauses 3.2 (Net-30), 4.1 (IP on full payment), and 5.2 (25% kill fee)."
                        self._run_chat(
                            messages=[
                                *messages,
                                {"role": "tool", "parts": [{"type": "text", "content": json.dumps(redline_summaries)}]},
                            ],
                            planned_content=final_text,
                            simulated_latency_ms=145.0,
                        )

                agent_span.set_attribute(
                    "gen_ai.output.messages",
                    json.dumps([{"role": "assistant", "parts": [{"type": "text", "content": final_text}]}]),
                )

            outcome.turns.append(
                TurnOutcome(
                    turn_id=turn_id,
                    prompt=prompt,
                    response=final_text,
                    conversation_id=conv_id,
                    tool_calls_executed=turn_tools,
                    invoice_overcharge_eur=invoice_overcharge_eur,
                    invoice_overcharge_usd=invoice_overcharge_usd,
                )
            )

        # In fixed mode, also demonstrate strict error reporting to Sentry's Tool Errors widget
        # on an actually unsupported currency ("XYZ") so judges can see real error telemetry.
        if self.mode == "fixed" and include_bad_currency_check:
            sentry_sdk.ai.set_conversation_id(f"{base_session_id}_error_guardrail")
            with sentry_sdk.start_span(
                name=f"invoke_agent {self.agent_name}",
                attributes={
                    "sentry.op": "gen_ai.invoke_agent",
                    "gen_ai.operation.name": "invoke_agent",
                    "gen_ai.agent.name": self.agent_name,
                    "gen_ai.pipeline.name": self.pipeline_name,
                    "gen_ai.input.messages": json.dumps(
                        [{"role": "user", "parts": [{"type": "text", "content": "Verify invoice inv_bad_currency"}]}]
                    ),
                },
            ) as err_agent_span:
                try:
                    self._run_tool("verify_invoice_math", {"invoice_id": "inv_bad_currency"})
                except Exception as exc:
                    outcome.bad_currency_error_caught = True
                    err_agent_span.set_attribute(
                        "gen_ai.output.messages",
                        json.dumps(
                            [
                                {
                                    "role": "assistant",
                                    "parts": [
                                        {
                                            "type": "text",
                                            "content": f"Blocked invoice verification: {exc}",
                                        }
                                    ],
                                }
                            ]
                        ),
                    )

        sentry_sdk.flush(timeout=15.0)
        return outcome
