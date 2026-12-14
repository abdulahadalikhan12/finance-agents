from reconciliation import matcher
from reconciliation.matcher import extract_refs, reconcile, resolve_customer

CUSTOMERS = {"C001": "Nordvik Logistik AB", "C002": "Lumen Bygg Oy", "C003": "Lumen Foods SAS"}


def invoices(*rows):
    return {i: {"invoice_id": i, "customer_id": c, "amount_open": a, "due_date": "2026-11-01"} for i, c, a in rows}


def line(lid, amount, payer, memo=""):
    return {"line_id": lid, "date": "2026-11-30", "amount": amount, "payer_name": payer, "memo": memo}


def test_reference_extraction_variants():
    assert extract_refs("Invoice INV-10023") == ["INV-10023"]
    assert extract_refs("inv 10023 payment") == ["INV-10023"]
    assert extract_refs("INV1O023") == ["INV-10023"]  # letter O typed instead of zero
    assert extract_refs("INV-10001 INV-10002") == ["INV-10001", "INV-10002"]
    assert extract_refs("PAYMENT") == []


def test_fuzzy_payer_names():
    assert resolve_customer("NORDVIK LOGISTIK AB", CUSTOMERS) == "C001"
    assert resolve_customer("NORDVIK LOGSTIK", CUSTOMERS) == "C001"  # typo
    assert resolve_customer("NORDVIK", CUSTOMERS) == "C001"
    assert resolve_customer("LUMEN", CUSTOMERS) is None  # two Lumen customers: do not guess
    assert resolve_customer("Stripe Payments Europe", CUSTOMERS) is None


def test_exact_reference_and_amount():
    res, ledger = reconcile([line("L1", "1200.50", "whoever", "INV-10001")], invoices(("INV-10001", "C001", "1200.50")), CUSTOMERS)
    assert res[0].status == "matched" and res[0].invoice_ids == ["INV-10001"] and ledger["INV-10001"] == 0


def test_partial_payment_reduces_open_balance():
    res, ledger = reconcile([line("L1", "400.00", "NORDVIK", "INV-10001")], invoices(("INV-10001", "C001", "1000.00")), CUSTOMERS)
    assert res[0].status == "partial" and ledger["INV-10001"] == 60000


def test_overpayment_with_reference_is_an_exception():
    res, _ = reconcile([line("L1", "1500.00", "NORDVIK", "INV-10001")], invoices(("INV-10001", "C001", "1000.00")), CUSTOMERS)
    assert res[0].status == "exception"


def test_one_payment_covering_several_invoices_without_reference():
    inv = invoices(("INV-1", "C001", "100.00"), ("INV-2", "C001", "250.00"), ("INV-3", "C001", "975.25"))
    res, ledger = reconcile([line("L1", "1075.25", "NORDVIK LOGISTIK")], inv, CUSTOMERS)
    assert res[0].status == "matched" and sorted(res[0].invoice_ids) == ["INV-1", "INV-3"]
    assert ledger["INV-2"] == 25000


def test_same_amount_twice_is_ambiguous_and_goes_to_review_offline(monkeypatch):
    monkeypatch.setattr(matcher, "chat_json", lambda *a, **k: None)
    inv = invoices(("INV-1", "C001", "2500.00"), ("INV-2", "C001", "2500.00"))
    res, ledger = reconcile([line("L1", "2500.00", "NORDVIK")], inv, CUSTOMERS)
    assert res[0].status == "exception" and len(res[0].candidates) == 2
    assert ledger == {"INV-1": 250000, "INV-2": 250000}  # nothing applied


def test_ambiguity_resolved_by_other_lines_before_llm(monkeypatch):
    monkeypatch.setattr(matcher, "chat_json", lambda *a, **k: (_ for _ in ()).throw(AssertionError("LLM not needed")))
    inv = invoices(("INV-10001", "C001", "2500.00"), ("INV-10002", "C001", "2500.00"))
    lines = [line("L1", "2500.00", "NORDVIK"), line("L2", "2500.00", "NORDVIK", "INV-10002")]
    res, _ = reconcile(lines, inv, CUSTOMERS)
    assert [r.status for r in res] == ["matched", "matched"] and res[0].invoice_ids == ["INV-10001"]


def test_llm_choice_is_accepted_only_if_confident_and_valid(monkeypatch):
    inv = invoices(("INV-1", "C001", "2500.00"), ("INV-2", "C001", "2500.00"))
    monkeypatch.setattr(matcher, "chat_json", lambda *a, **k: {"option": 1, "confidence": 0.9, "reason": "older"})
    assert reconcile([line("L1", "2500.00", "NORDVIK")], inv, CUSTOMERS)[0][0].invoice_ids == ["INV-2"]
    monkeypatch.setattr(matcher, "chat_json", lambda *a, **k: {"option": 1, "confidence": 0.5})
    assert reconcile([line("L1", "2500.00", "NORDVIK")], inv, CUSTOMERS)[0][0].status == "exception"
    monkeypatch.setattr(matcher, "chat_json", lambda *a, **k: {"option": 7, "confidence": 0.99})
    assert reconcile([line("L1", "2500.00", "NORDVIK")], inv, CUSTOMERS)[0][0].status == "exception"


def test_unknown_reference_and_double_payment():
    inv = invoices(("INV-10001", "C001", "100.00"))
    lines = [line("L1", "100.00", "NORDVIK", "INV-10001"), line("L2", "100.00", "NORDVIK", "INV-10001"),
             line("L3", "100.00", "NORDVIK", "INV-99999")]
    res, _ = reconcile(lines, inv, CUSTOMERS)
    assert [r.status for r in res] == ["matched", "exception", "exception"]
    assert "already settled" in res[1].note and "not found" in res[2].note
