"""Unit tests for ClauseCheck contract & invoice audit tools."""

from __future__ import annotations

import copy
import pytest

from clausecheck import corpus
from clausecheck.tools import (
    CurrencyRateLookupError,
    draft_redline,
    extract_clauses,
    load_document,
    lookup_policy,
    verify_invoice_math,
)


def test_load_document_full_vs_compact() -> None:
    full = load_document("sow_northwind_2026", compact=False)
    compact = load_document("sow_northwind_2026", compact=True)

    assert "full_text" in full
    assert len(full["full_text"]) > 4000
    assert full["contract_rate_eur"] == 95.0

    assert "full_text" not in compact
    assert set(compact["available_sections"]) == {"payment_terms", "ip_transfer", "kill_fee"}
    assert compact["doc_id"] == "sow_northwind_2026"


def test_load_document_unknown_raises() -> None:
    with pytest.raises(KeyError, match="Unknown document"):
        load_document("nonexistent_doc")


@pytest.mark.parametrize(
    ("section", "expected_clause_id"),
    [
        ("payment_terms", "3.2"),
        ("ip_transfer", "4.1"),
        ("kill_fee", "5.2"),
    ],
)
def test_extract_clauses_valid_sections(section: str, expected_clause_id: str) -> None:
    res = extract_clauses("sow_northwind_2026", section)
    assert res["doc_id"] == "sow_northwind_2026"
    assert res["section"] == section
    assert res["clause_id"] == expected_clause_id
    assert len(res["text"]) > 20


def test_extract_clauses_invalid_doc_or_section() -> None:
    with pytest.raises(KeyError, match="Unknown document"):
        extract_clauses("missing_doc", "payment_terms")
    with pytest.raises(KeyError, match="Unknown section"):
        extract_clauses("sow_northwind_2026", "nonexistent_section")


@pytest.mark.parametrize("rule_key", ["payment_terms", "ip_transfer", "kill_fee", "hourly_rate"])
def test_lookup_policy_all_rules(rule_key: str) -> None:
    res = lookup_policy(rule_key)
    assert res["rule_key"] == rule_key
    assert "rule" in res


def test_lookup_policy_unknown_raises() -> None:
    with pytest.raises(KeyError, match="Unknown policy rule"):
        lookup_policy("unknown_rule")


@pytest.mark.parametrize(
    ("raw_currency", "expected_norm", "expected_fx"),
    [
        ("EUR", "EUR", 1.08),
        ("eur", "EUR", 1.08),
        (" eur ", "EUR", 1.08),
        ("GBP", "GBP", 1.27),
        ("usd", "USD", 1.00),
    ],
)
def test_verify_invoice_math_currency_normalization(
    monkeypatch: pytest.MonkeyPatch,
    raw_currency: str,
    expected_norm: str,
    expected_fx: float,
) -> None:
    invoices_copy = copy.deepcopy(corpus.INVOICES)
    invoices_copy["inv_eu_2026_09"]["currency"] = raw_currency
    monkeypatch.setattr("clausecheck.tools.INVOICES", invoices_copy)

    res = verify_invoice_math("inv_eu_2026_09", buggy=False)
    assert res["ok"] is True
    assert res["currency"] == expected_norm
    assert res["fx_to_usd"] == expected_fx
    assert res["overcharge_eur"] == 420.0
    assert res["overcharge_usd"] == round(420.0 * expected_fx, 2)


def test_verify_invoice_math_exact_overcharge_math() -> None:
    res = verify_invoice_math("inv_eu_2026_09", buggy=False)
    assert res["ok"] is True
    assert res["reported_total_eur"] == 2700.0
    assert res["expected_total_eur"] == 2280.0
    assert res["overcharge_eur"] == 420.0
    assert res["overcharge_usd"] == 453.6
    assert res["expected_total_usd"] == 2462.4
    assert len(res["discrepancies"]) == 2

    by_line = {d["line_id"]: d for d in res["discrepancies"]}
    assert by_line["LI-2"]["issue"] == "rate_mismatch"
    assert by_line["LI-2"]["overcharge_eur"] == 80.0
    assert by_line["LI-3"]["issue"] == "unauthorized_surcharge"
    assert by_line["LI-3"]["overcharge_eur"] == 340.0


def test_verify_invoice_math_buggy_swallows_uppercase_eur() -> None:
    res = verify_invoice_math("inv_eu_2026_09", buggy=True)
    assert res["ok"] is False
    assert res["error"] == "rate_unavailable"
    assert "EUR" in res["message"]


def test_verify_invoice_math_unsupported_currency_raises() -> None:
    with pytest.raises(CurrencyRateLookupError, match="XYZ"):
        verify_invoice_math("inv_bad_currency", buggy=False)


def test_verify_invoice_math_unknown_invoice_raises() -> None:
    with pytest.raises(KeyError, match="Unknown invoice"):
        verify_invoice_math("inv_does_not_exist", buggy=False)


def test_draft_redline_valid_and_invalid() -> None:
    res = draft_redline("sow_northwind_2026", "3.2", "Net-30 with 1.5% monthly late fee.")
    assert res["status"] == "redline_ready"
    assert res["clause_id"] == "3.2"
    assert "Net-60" in res["original_text"]
    assert "Net-30" in res["proposed_text"]

    with pytest.raises(KeyError, match="Unknown document"):
        draft_redline("missing_doc", "3.2", "text")
    with pytest.raises(KeyError, match="Clause 9.9 not found"):
        draft_redline("sow_northwind_2026", "9.9", "text")
