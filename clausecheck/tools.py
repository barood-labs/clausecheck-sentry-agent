"""ClauseCheck agent tools with buggy vs. fixed implementations."""

from __future__ import annotations

from typing import Any

from .corpus import DOCUMENTS, FREELANCER_POLICY, FX_TO_USD, INVOICES


class CurrencyRateLookupError(ValueError):
    """Raised when an invoice currency has no valid FX conversion rate."""


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "load_document",
        "description": "Load a contract or SOW document (full text or compact section index).",
        "parameters": {"doc_id": "string", "compact": "boolean"},
    },
    {
        "name": "extract_clauses",
        "description": "Extract a specific clause section (payment_terms, ip_transfer, kill_fee) from a contract.",
        "parameters": {"doc_id": "string", "section": "string"},
    },
    {
        "name": "lookup_policy",
        "description": "Look up freelancer baseline contract policy rules for a clause category.",
        "parameters": {"rule_key": "string"},
    },
    {
        "name": "verify_invoice_math",
        "description": "Verify invoice line items against SOW contracted rate, check unauthorized fees, and convert to USD.",
        "parameters": {"invoice_id": "string"},
    },
    {
        "name": "draft_redline",
        "description": "Generate a structured redline diff and risk rating for a non-compliant contract clause.",
        "parameters": {"doc_id": "string", "clause_id": "string", "proposed_text": "string"},
    },
]


def load_document(doc_id: str, compact: bool = False) -> dict[str, Any]:
    if doc_id not in DOCUMENTS:
        raise KeyError(f"Unknown document: {doc_id}")
    doc = DOCUMENTS[doc_id]
    if compact:
        return {
            "doc_id": doc["doc_id"],
            "title": doc["title"],
            "currency": doc["currency"],
            "contract_rate_eur": doc["contract_rate_eur"],
            "available_sections": list(doc["sections"].keys()),
        }
    return {
        "doc_id": doc["doc_id"],
        "title": doc["title"],
        "currency": doc["currency"],
        "contract_rate_eur": doc["contract_rate_eur"],
        "full_text": doc["full_text"],
    }


def extract_clauses(doc_id: str, section: str) -> dict[str, Any]:
    if doc_id not in DOCUMENTS:
        raise KeyError(f"Unknown document: {doc_id}")
    sections = DOCUMENTS[doc_id]["sections"]
    if section not in sections:
        raise KeyError(f"Unknown section '{section}' in {doc_id}")
    return {"doc_id": doc_id, "section": section, **sections[section]}


def lookup_policy(rule_key: str) -> dict[str, Any]:
    if rule_key not in FREELANCER_POLICY:
        raise KeyError(f"Unknown policy rule: {rule_key}")
    return {"rule_key": rule_key, **FREELANCER_POLICY[rule_key]}


def verify_invoice_math(invoice_id: str, *, buggy: bool = False) -> dict[str, Any]:
    """Verify invoice line items against SOW rules and compute USD equivalent.

    In buggy mode:
    - Looks up FX rates in a lowercase-only table using the uppercase invoice currency ("EUR").
    - Swallows the lookup miss and returns a soft JSON dict {"ok": False, "error": "rate_unavailable"}
      instead of raising an exception, so Sentry records status="ok" and the agent retries 3x.
    """
    if invoice_id not in INVOICES:
        raise KeyError(f"Unknown invoice: {invoice_id}")

    inv = INVOICES[invoice_id]
    doc = DOCUMENTS[inv["doc_id"]]
    contract_rate = float(doc["contract_rate_eur"])
    currency = str(inv["currency"])

    if buggy:
        # BUG: table keys are lowercase ("eur"), but invoice currency is uppercase ("EUR").
        # Worse: swallows the failure as a soft dict so the tool span still looks "ok".
        buggy_fx_table = {k.lower(): v for k, v in FX_TO_USD.items()}
        if currency not in buggy_fx_table:
            return {
                "invoice_id": invoice_id,
                "ok": False,
                "error": "rate_unavailable",
                "message": f"No FX rate found for currency '{currency}'",
            }
        fx_rate = buggy_fx_table[currency]
    else:
        normalized_currency = currency.strip().upper()
        if normalized_currency not in FX_TO_USD:
            raise CurrencyRateLookupError(
                f"Unsupported invoice currency '{normalized_currency}' for invoice {invoice_id}"
            )
        fx_rate = FX_TO_USD[normalized_currency]

    discrepancies: list[dict[str, Any]] = []
    expected_total = 0.0
    reported_total = 0.0

    for item in inv["line_items"]:
        amount = float(item["amount"])
        reported_total += amount
        desc_lower = item["desc"].lower()
        if "expedited" in desc_lower or "surcharge" in desc_lower:
            discrepancies.append(
                {
                    "line_id": item["id"],
                    "issue": "unauthorized_surcharge",
                    "billed": amount,
                    "expected": 0.0,
                    "overcharge_eur": round(amount, 2),
                }
            )
            continue

        expected_line = round(float(item["hours"]) * contract_rate, 2)
        expected_total += expected_line
        if abs(amount - expected_line) > 0.01:
            discrepancies.append(
                {
                    "line_id": item["id"],
                    "issue": "rate_mismatch",
                    "billed_rate": item["rate"],
                    "contract_rate": contract_rate,
                    "billed": amount,
                    "expected": expected_line,
                    "overcharge_eur": round(amount - expected_line, 2),
                }
            )

    overcharge_eur = round(reported_total - expected_total, 2)
    return {
        "invoice_id": invoice_id,
        "ok": True,
        "currency": currency.strip().upper(),
        "fx_to_usd": fx_rate,
        "reported_total_eur": round(reported_total, 2),
        "expected_total_eur": round(expected_total, 2),
        "overcharge_eur": overcharge_eur,
        "overcharge_usd": round(overcharge_eur * fx_rate, 2),
        "expected_total_usd": round(expected_total * fx_rate, 2),
        "discrepancies": discrepancies,
    }


def draft_redline(doc_id: str, clause_id: str, proposed_text: str) -> dict[str, Any]:
    if doc_id not in DOCUMENTS:
        raise KeyError(f"Unknown document: {doc_id}")
    doc = DOCUMENTS[doc_id]
    original = None
    for sec in doc["sections"].values():
        if sec["clause_id"] == clause_id:
            original = sec["text"]
            break
    if original is None:
        raise KeyError(f"Clause {clause_id} not found in {doc_id}")
    return {
        "doc_id": doc_id,
        "clause_id": clause_id,
        "status": "redline_ready",
        "original_text": original,
        "proposed_text": proposed_text,
    }
