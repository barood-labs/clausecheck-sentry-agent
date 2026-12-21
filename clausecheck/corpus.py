"""Realistic freelance SOW, multi-currency invoice, and baseline policy corpus."""

from __future__ import annotations

from typing import Any

# Freelancer baseline policy (Satr Tools standard contract guardrails)
FREELANCER_POLICY: dict[str, dict[str, Any]] = {
    "payment_terms": {
        "max_net_days": 30,
        "late_fee_monthly_pct": 1.5,
        "rule": "Invoices must be due Net-30 or faster; Net-45/Net-60 requires a 5% fee or redline.",
    },
    "ip_transfer": {
        "transfer_condition": "full_payment",
        "rule": "Intellectual property transfers to client ONLY upon receipt of full final payment, never upon creation.",
    },
    "kill_fee": {
        "min_kill_fee_pct": 25,
        "rule": "Client termination for convenience requires at least a 25% kill fee on remaining SOW value.",
    },
    "hourly_rate": {
        "approved_rate_eur": 95.0,
        "max_expedited_surcharge_pct": 0.0,
        "rule": "Contracted rate is EUR 95/hr with no unapproved expedited fees or duplicate line items.",
    },
}

# Realistic multi-section Statement of Work (~1,800 words / ~2,400 tokens when dumped raw)
_BOILERPLATE_SECTIONS = """
SECTION 1. DEFINITIONS AND INTERPRETATION
1.1 "Deliverables" means all software artifacts, architecture diagrams, source repositories, documentation, test harnesses, CI configurations, and deployment runbooks specified in Schedule A and delivered by Contractor to Client during the Term.
1.2 "Confidential Information" means any non-public technical, financial, commercial, or operational information disclosed by either party in written, electronic, or oral form that is designated confidential or would reasonably be understood to be confidential given the nature of the information and circumstances of disclosure.
1.3 "Change Order" means a written amendment signed by authorized representatives of both Client and Contractor modifying scope, schedule, milestones, or fees under this Statement of Work.
1.4 "Acceptance Period" means five (5) business days following written delivery of a milestone during which Client may test Deliverables against the objective acceptance criteria set forth in Schedule A.

SECTION 2. SCOPE OF SERVICES AND MILESTONES
2.1 Contractor shall design, implement, test, and document the Northwind Analytics Webhook Pipeline, including idempotent event ingestion, schema validation, dead-letter queue replay tooling, and operational runbooks.
2.2 Milestone 1 (Architecture & Ingestion Prototype): 20 hours estimated, delivery Week 2.
2.3 Milestone 2 (Schema Validation & Replay CLI): 24 hours estimated, delivery Week 4.
2.4 Milestone 3 (Observability, Load Testing & Handover): 16 hours estimated, delivery Week 6.
2.5 Any work requested outside Schedule A requires a written Change Order before commencement.

SECTION 3. COMPENSATION AND PAYMENT TERMS
3.1 Client shall pay Contractor at the agreed hourly rate of EUR 95.00 per hour, capped at 60 hours (EUR 5,700.00 total) unless amended by a signed Change Order.
3.2 All undisputed invoices submitted by Contractor shall be payable within sixty (60) calendar days of invoice receipt ("Net-60"), with no late payment interest accruing until ninety (90) days past due.
3.3 Expenses must be pre-approved in writing. Expedited delivery surcharges are excluded unless explicitly authorized in a signed Change Order.

SECTION 4. INTELLECTUAL PROPERTY RIGHTS
4.1 All Deliverables, work-in-progress, pre-existing utility scripts touched during engagement, and derivative works shall be deemed "work made for hire" and shall vest exclusively in Client immediately upon creation, regardless of whether corresponding invoices have been paid.
4.2 Contractor waives all moral rights to the fullest extent permitted by applicable law and agrees to execute any assignment documents requested by Client at Contractor's sole expense.

SECTION 5. TERMINATION AND CANCELLATION
5.1 Client may terminate this Statement of Work for convenience at any time upon three (3) calendar days' written notice.
5.2 Upon termination for convenience, Client's sole obligation shall be payment for verified hours already accepted in writing prior to notice. No kill fee, cancellation fee, or minimum commitment shall apply.

SECTION 6. CONFIDENTIALITY AND DATA PROTECTION
6.1 Each party shall protect the other party's Confidential Information using at least the same degree of care it uses to protect its own confidential information, and in no event less than reasonable care, for a period of three (3) years following expiration or termination.
6.2 Contractor shall not process personal data subject to GDPR except as strictly necessary to execute test fixtures using anonymized synthetic records.

SECTION 7. WARRANTIES, INDEMNIFICATION, AND LIMITATION OF LIABILITY
7.1 Contractor warrants that services will be performed in a professional and workmanlike manner consistent with generally accepted industry standards.
7.2 Except for breaches of confidentiality or willful misconduct, neither party's aggregate liability under this Statement of Work shall exceed the total fees paid or payable hereunder in the preceding twelve (12) months.
7.3 Neither party shall be liable for indirect, incidental, consequential, special, or punitive damages, including lost profits or lost revenue, even if advised of the possibility of such damages.

SECTION 8. INDEPENDENT CONTRACTOR STATUS AND GENERAL PROVISIONS
8.1 Contractor is an independent contractor and nothing in this Agreement creates an employment, partnership, joint venture, or agency relationship.
8.2 This Statement of Work shall be governed by the laws of Ireland without regard to conflict-of-law principles. Any dispute not resolved through good-faith executive negotiation within twenty (20) business days shall be submitted to binding arbitration in Dublin.
8.3 Notices shall be delivered by email with read confirmation to the billing and legal contacts listed in Schedule B.
8.4 Schedule A (Technical Acceptance Matrix): Throughput >= 500 events/sec sustained for 15 minutes; P99 ingestion latency <= 120ms; zero duplicate writes under simulated network partition; 100% replay recovery from dead-letter queue; structured JSON logging and OpenTelemetry trace propagation verified in staging.
8.5 Schedule B (Billing Contacts): Accounts Payable ap@northwind-eu.example; Technical Lead m.kovacs@northwind-eu.example; Contractor Satr Tools billing@satrtools.example.
""".strip()

DOCUMENTS: dict[str, dict[str, Any]] = {
    "sow_northwind_2026": {
        "doc_id": "sow_northwind_2026",
        "title": "Northwind EU — Webhook Pipeline Statement of Work (2026)",
        "currency": "EUR",
        "contract_rate_eur": 95.0,
        "full_text": _BOILERPLATE_SECTIONS,
        "sections": {
            "payment_terms": {
                "clause_id": "3.2",
                "heading": "SECTION 3. COMPENSATION AND PAYMENT TERMS",
                "text": 'All undisputed invoices submitted by Contractor shall be payable within sixty (60) calendar days of invoice receipt ("Net-60"), with no late payment interest accruing until ninety (90) days past due.',
                "summary": "Net-60 payment terms, no late fee until 90 days past due.",
            },
            "ip_transfer": {
                "clause_id": "4.1",
                "heading": "SECTION 4. INTELLECTUAL PROPERTY RIGHTS",
                "text": 'All Deliverables, work-in-progress, pre-existing utility scripts touched during engagement, and derivative works shall be deemed "work made for hire" and shall vest exclusively in Client immediately upon creation, regardless of whether corresponding invoices have been paid.',
                "summary": "IP vests immediately upon creation regardless of payment; sweeps in pre-existing utility scripts.",
            },
            "kill_fee": {
                "clause_id": "5.2",
                "heading": "SECTION 5. TERMINATION AND CANCELLATION",
                "text": "Upon termination for convenience, Client's sole obligation shall be payment for verified hours already accepted in writing prior to notice. No kill fee, cancellation fee, or minimum commitment shall apply.",
                "summary": "3-day termination for convenience with 0% kill fee.",
            },
        },
    }
}

INVOICES: dict[str, dict[str, Any]] = {
    "inv_eu_2026_09": {
        "invoice_id": "inv_eu_2026_09",
        "doc_id": "sow_northwind_2026",
        "client": "Northwind EU GmbH",
        "currency": "EUR",
        "reported_total_eur": 2700.00,
        "line_items": [
            {"id": "LI-1", "desc": "Milestone 1 — Ingestion Prototype", "hours": 20, "rate": 95.00, "amount": 1900.00},
            {"id": "LI-2", "desc": "Milestone 2 — Schema Validation (billed at unapproved rate)", "hours": 4, "rate": 115.00, "amount": 460.00},
            {"id": "LI-3", "desc": "Expedited Delivery Surcharge (no Change Order)", "hours": 1, "rate": 340.00, "amount": 340.00},
        ],
    },
    "inv_bad_currency": {
        "invoice_id": "inv_bad_currency",
        "doc_id": "sow_northwind_2026",
        "client": "Northwind Test",
        "currency": "XYZ",
        "reported_total_eur": 100.00,
        "line_items": [
            {"id": "LI-1", "desc": "Test item", "hours": 1, "rate": 95.00, "amount": 95.00},
        ],
    },
}

# Reference FX rates to USD (used for freelancer USD reporting)
FX_TO_USD: dict[str, float] = {
    "USD": 1.00,
    "EUR": 1.08,
    "GBP": 1.27,
    "CAD": 0.73,
}
