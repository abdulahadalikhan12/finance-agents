"""Collections agent as a LangGraph pipeline:

    segment -> decide -> guardrails -> draft -> audit

python -m collections_agent.graph --invoices samples/reconciliation/invoices_after_reconciliation.csv
"""
import argparse
import csv
import json
from collections import Counter
from datetime import date
from pathlib import Path
from typing import TypedDict

from langgraph.graph import END, StateGraph

from .drafting import draft
from .policy import audit, check_email, decide, plan_touches, segment


class State(TypedDict, total=False):
    as_of: date
    invoices: list[dict]
    history: list[dict]
    customers: dict[str, dict]
    last_contact: dict[str, date | None]
    segments: dict[str, dict]
    plan: list[dict]
    touches: list[dict]
    emails: list[dict]
    violations: list[str]


def segment_node(s: State) -> State:
    segs = {}
    for cid in s["customers"]:
        seg, stats = segment([h for h in s["history"] if h["customer_id"] == cid])
        segs[cid] = {"segment": seg, **stats}
    return {"segments": segs}


def decide_node(s: State) -> State:
    plan = []
    for inv in s["invoices"]:
        if float(inv["amount_open"]) <= 0:
            continue
        seg = s["segments"][inv["customer_id"]]["segment"]
        action, reason = decide(inv, seg, s["as_of"])
        plan.append({**{k: inv[k] for k in ("invoice_id", "customer_id", "customer_name", "due_date", "amount_open")},
                     "days_overdue": (s["as_of"] - date.fromisoformat(inv["due_date"])).days, "segment": seg,
                     "action": action, "final_action": action, "reason": reason, "touch_id": "", "next_eligible": ""})
    return {"plan": plan}


def guardrails_node(s: State) -> State:
    plan = [dict(r) for r in s["plan"]]
    contacts = dict(s["last_contact"])  # plan_touches updates this copy
    touches = plan_touches(plan, contacts, s["as_of"])
    return {"plan": plan, "touches": touches}


def draft_node(s: State) -> State:
    disputed = {r["invoice_id"] for r in s["plan"] if r["action"] == "hold_dispute"}
    emails = []
    for t in s["touches"]:
        if t["channel"] != "email":
            continue
        rows = [r for r in s["plan"] if r["invoice_id"] in t["invoice_ids"]]
        emails.append({"touch_id": t["touch_id"], "to": s["customers"][t["customer_id"]]["email"],
                       "segment": t["segment"], "severity": t["severity"],
                       **draft(t, s["customers"][t["customer_id"]], rows, disputed)})
    return {"emails": emails}


def audit_node(s: State) -> State:
    v = audit(s["plan"], s["touches"], s["last_contact"], s["as_of"])
    disputed = {r["invoice_id"] for r in s["plan"] if r["action"] == "hold_dispute"}
    by_id = {t["touch_id"]: t for t in s["touches"]}
    for e in s["emails"]:
        v += [f"{e['touch_id']}: {p}" for p in check_email(e["body"], by_id[e["touch_id"]], disputed)]
    return {"violations": v}


def build_graph():
    g = StateGraph(State)
    for name, fn in [("segment", segment_node), ("decide", decide_node), ("guardrails", guardrails_node),
                     ("draft", draft_node), ("audit", audit_node)]:
        g.add_node(name, fn)
    g.set_entry_point("segment")
    g.add_edge("segment", "decide")
    g.add_edge("decide", "guardrails")
    g.add_edge("guardrails", "draft")
    g.add_edge("draft", "audit")
    g.add_edge("audit", END)
    return g.compile()


def read(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def run(invoices: Path, data: Path, out: Path, as_of: date) -> dict:
    contacts = {r["customer_id"]: date.fromisoformat(r["last_contacted"]) if r["last_contacted"] else None
                for r in read(data / "contacts.csv")}
    state = build_graph().invoke({
        "as_of": as_of, "invoices": read(invoices), "history": read(data / "payment_history.csv"),
        "customers": {c["customer_id"]: c for c in read(data / "customers.csv")}, "last_contact": contacts,
    })
    if state["violations"]:
        raise SystemExit("guardrail violations:\n" + "\n".join(state["violations"]))

    out.mkdir(parents=True, exist_ok=True)
    with (out / "action_plan.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(state["plan"][0]))
        w.writeheader()
        w.writerows(sorted(state["plan"], key=lambda r: (r["customer_id"], r["invoice_id"])))
    with (out / "drafted_emails.md").open("w", encoding="utf-8") as f:
        for e in state["emails"]:
            f.write(f"## {e['touch_id']}  to: {e['to']}  ({e['segment']}, {e['severity']}, {e['source']})\n\n"
                    f"**Subject:** {e['subject']}\n\n```\n{e['body']}\n```\n\n")
    summary = {
        "as_of": as_of.isoformat(),
        "open_invoices": len(state["plan"]),
        "customers_by_segment": dict(Counter(v["segment"] for v in state["segments"].values())),
        "proposed_action": dict(Counter(r["action"] for r in state["plan"])),
        "final_action": dict(Counter(r["final_action"] for r in state["plan"])),
        "customer_touches": dict(Counter(t["channel"] for t in state["touches"])),
        "emails_drafted": len(state["emails"]),
        "email_source": dict(Counter(e["source"] for e in state["emails"])),
        "guardrail_violations": 0,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--invoices", type=Path, default=Path("data/invoices.csv"))
    ap.add_argument("--data", type=Path, default=Path("data"))
    ap.add_argument("--out", type=Path, default=Path("samples/collections"))
    ap.add_argument("--as-of", type=date.fromisoformat, default=date(2026, 12, 1))
    a = ap.parse_args()
    print(json.dumps(run(a.invoices, a.data, a.out, a.as_of), indent=2))
