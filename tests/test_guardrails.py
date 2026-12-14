from datetime import date

import pytest

from collections_agent import drafting
from collections_agent.graph import build_graph
from collections_agent.policy import audit, check_email, decide, plan_touches, segment

AS_OF = date(2026, 12, 1)


def inv(inv_id, cid="C001", due="2026-11-01", amount="1000.00", disputed=0):
    return {"invoice_id": inv_id, "customer_id": cid, "customer_name": "Nordvik Bygg AB", "due_date": due,
            "amount_open": amount, "disputed": disputed, "dispute_reason": "price differs from PO" if disputed else ""}


def run_graph(invoices, last_contact=None, history=None):
    customers = {c: {"customer_id": c, "name": f"Customer {c}", "email": f"{c}@x.example"}
                 for c in {i["customer_id"] for i in invoices}}
    return build_graph().invoke({"as_of": AS_OF, "invoices": invoices, "history": history or [],
                                 "customers": customers, "last_contact": last_contact or {}})


def test_disputed_invoice_is_held_and_never_emailed():
    state = run_graph([inv("INV-10001", disputed=1), inv("INV-10002")])
    plan = {r["invoice_id"]: r for r in state["plan"]}
    assert plan["INV-10001"]["final_action"] == "hold_dispute"
    assert plan["INV-10001"]["touch_id"] == ""
    assert all("INV-10001" not in e["body"] for e in state["emails"])
    assert any("INV-10002" in e["body"] for e in state["emails"])
    assert state["violations"] == []


def test_customer_with_only_disputed_invoices_gets_no_touch():
    state = run_graph([inv("INV-10001", disputed=1), inv("INV-10002", disputed=1)])
    assert state["touches"] == [] and state["emails"] == []


def test_one_touch_per_customer_even_with_many_overdue_invoices():
    invoices = [inv(f"INV-1000{n}", due=f"2026-11-0{n}") for n in range(1, 6)]
    state = run_graph(invoices)
    assert len(state["touches"]) == 1 and len(state["emails"]) == 1
    assert all(f"INV-1000{n}" in state["emails"][0]["body"] for n in range(1, 6))


@pytest.mark.parametrize("days_ago,deferred", [(0, True), (4, True), (5, False), (9, False)])
def test_five_day_cooldown(days_ago, deferred):
    last = date.fromordinal(AS_OF.toordinal() - days_ago)
    state = run_graph([inv("INV-10001")], last_contact={"C001": last})
    assert (state["plan"][0]["final_action"] == "deferred_cooldown") is deferred
    assert (len(state["touches"]) == 0) is deferred


def test_audit_catches_violations():
    plan = [{"invoice_id": "INV-1", "action": "hold_dispute"}]
    touches = [{"touch_id": "T-C1", "customer_id": "C1", "invoice_ids": ["INV-1"]},
               {"touch_id": "T-C1b", "customer_id": "C1", "invoice_ids": []}]
    v = audit(plan, touches, {"C1": date(2026, 11, 30)}, AS_OF)
    assert any("disputed" in x for x in v) and any("more than one" in x for x in v) and any("cooldown" in x for x in v)


def test_segments_and_ladder():
    assert segment([])[0] == "new"
    assert segment([{"days_late": 2, "disputed": 0}] * 5)[0] == "reliable"
    assert segment([{"days_late": 40, "disputed": 0}] * 5)[0] == "at_risk"
    assert segment([{"days_late": 0, "disputed": 1}] * 2)[0] == "at_risk"
    assert decide(inv("I", due="2026-12-10"), "reliable", AS_OF)[0] == "no_action"
    assert decide(inv("I", due="2026-11-28"), "reliable", AS_OF)[0] == "gentle_reminder"
    assert decide(inv("I", due="2026-11-28"), "at_risk", AS_OF)[0] == "firm_reminder"
    assert decide(inv("I", due="2026-08-01"), "slow", AS_OF)[0] == "escalate"
    assert decide(inv("I", due="2026-10-15", amount="30000"), "reliable", AS_OF)[0] == "call_task"


def test_call_touch_absorbs_email_invoices():
    plan = [{"invoice_id": "A", "customer_id": "C1", "action": "call_task", "segment": "slow", "final_action": "call_task"},
            {"invoice_id": "B", "customer_id": "C1", "action": "gentle_reminder", "segment": "slow", "final_action": "gentle_reminder"}]
    touches = plan_touches(plan, {}, AS_OF)
    assert len(touches) == 1 and touches[0]["channel"] == "call"
    assert {r["final_action"] for r in plan} == {"call_task"}


def test_check_email_rules():
    touch = {"invoice_ids": ["INV-10002"], "severity": "gentle"}
    assert check_email("Please pay INV-10002.", touch, {"INV-10001"}) == []
    assert check_email("Please pay INV-10002 and INV-10001.", touch, {"INV-10001"})  # disputed mentioned
    assert check_email("Please pay.", touch, set())  # invoice missing
    assert check_email("Pay INV-10002 or we pass this to a debt collector.", touch, set())  # tone


def test_bad_llm_draft_falls_back_to_template(monkeypatch):
    # The LLM mentions a disputed invoice and threatens legal action: the draft must be rejected.
    monkeypatch.setattr(drafting, "chat", lambda *a, **k: "Subject: Pay now\nPay INV-10002 and INV-10001 or face legal action.")
    state = run_graph([inv("INV-10001", disputed=1), inv("INV-10002", due="2026-11-28")])
    email = state["emails"][0]
    assert email["source"] == "template" and "disputed" in email["rejected"]
    assert "INV-10001" not in email["body"] and state["violations"] == []


def test_good_llm_draft_is_used(monkeypatch):
    monkeypatch.setattr(drafting, "chat", lambda *a, **k: "Subject: Quick reminder\nHi, INV-10002 is a few days late. Thanks!")
    state = run_graph([inv("INV-10002", due="2026-11-28")])
    assert state["emails"][0]["source"] == "llm"
