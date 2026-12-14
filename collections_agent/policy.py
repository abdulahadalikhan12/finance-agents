"""Segmentation, next-action rules and guardrails. No LLM in here: this is the
part that has to be predictable and auditable."""
import re
from datetime import date, timedelta
from statistics import mean

COOLDOWN_DAYS = 5
LARGE_BALANCE = 25_000.0
EMAIL_ACTIONS = {"gentle_reminder", "firm_reminder"}
TOUCH_ACTIONS = EMAIL_ACTIONS | {"call_task"}

# (minimum days overdue, action); the last step reached wins.
LADDER = {
    "reliable": [(0, "gentle_reminder"), (20, "firm_reminder"), (60, "call_task"), (90, "escalate")],
    "new":      [(0, "gentle_reminder"), (20, "firm_reminder"), (60, "call_task"), (90, "escalate")],
    "slow":     [(0, "gentle_reminder"), (10, "firm_reminder"), (45, "call_task"), (75, "escalate")],
    "at_risk":  [(0, "firm_reminder"), (30, "call_task"), (60, "escalate")],
}
# Words a reminder in a given tone must not contain.
BANNED = {
    "gentle": ["legal", "collection agency", "debt collector", "final notice", "court", "suspend"],
    "firm": ["court", "debt collector", "lawsuit"],
}


def segment(history: list[dict]) -> tuple[str, dict]:
    """Risk segment from a customer's paid-invoice history."""
    if not history:
        return "new", {"paid_invoices": 0, "avg_days_late": None, "disputes": 0}
    late = [int(h["days_late"]) for h in history]
    disputes = sum(int(h["disputed"]) for h in history)
    stats = {"paid_invoices": len(late), "avg_days_late": round(mean(late), 1), "disputes": disputes}
    if disputes >= 2 or stats["avg_days_late"] > 25:
        return "at_risk", stats
    if stats["avg_days_late"] > 7:
        return "slow", stats
    return "reliable", stats


def decide(inv: dict, seg: str, as_of: date) -> tuple[str, str]:
    """Next action for one invoice, ignoring contact frequency (handled in plan_touches)."""
    if int(inv["disputed"]):
        return "hold_dispute", f"disputed: {inv['dispute_reason']}"
    overdue = (as_of - date.fromisoformat(inv["due_date"])).days
    if overdue < 0:
        return "no_action", f"due in {-overdue} days"
    action = [a for days, a in LADDER[seg] if overdue >= days][-1]
    if action in EMAIL_ACTIONS and float(inv["amount_open"]) >= LARGE_BALANCE and overdue >= 30:
        return "call_task", f"{overdue} days overdue, large balance"
    return action, f"{overdue} days overdue, segment {seg}"


def plan_touches(plan: list[dict], last_contact: dict[str, date | None], as_of: date) -> list[dict]:
    """Collapse per-invoice actions into at most one customer touch, respecting the cooldown.

    Mutates plan rows (final_action, touch_id, next_eligible) and returns the touches.
    Disputed and escalated invoices are never part of a customer touch.
    """
    touches = []
    for cid in sorted({r["customer_id"] for r in plan}):
        rows = [r for r in plan if r["customer_id"] == cid and r["action"] in TOUCH_ACTIONS]
        if not rows:
            continue
        last = last_contact.get(cid)
        if last and (as_of - last).days < COOLDOWN_DAYS:
            for r in rows:
                r["final_action"] = "deferred_cooldown"
                r["next_eligible"] = (last + timedelta(days=COOLDOWN_DAYS)).isoformat()
            continue
        channel = "call" if any(r["action"] == "call_task" for r in rows) else "email"
        severity = "firm" if any(r["action"] != "gentle_reminder" for r in rows) else "gentle"
        touch = {"touch_id": f"T-{cid}", "customer_id": cid, "channel": channel, "severity": severity,
                 "invoice_ids": [r["invoice_id"] for r in rows], "segment": rows[0]["segment"]}
        for r in rows:
            r["touch_id"] = touch["touch_id"]
            if channel == "call":  # one call covers every chased invoice of this customer
                r["final_action"] = "call_task"
        touches.append(touch)
        last_contact[cid] = as_of
    return touches


def check_email(body: str, touch: dict, disputed_ids: set[str]) -> list[str]:
    """Problems with a drafted email; empty list means it may go out."""
    problems = []
    mentioned = set(re.findall(r"INV-\d{5}", body))
    if missing := set(touch["invoice_ids"]) - mentioned:
        problems.append(f"missing invoices {sorted(missing)}")
    if bad := mentioned & disputed_ids:
        problems.append(f"mentions disputed invoices {sorted(bad)}")
    if extra := mentioned - set(touch["invoice_ids"]) - disputed_ids:
        problems.append(f"mentions invoices outside this touch {sorted(extra)}")
    for word in BANNED[touch["severity"]]:
        if word in body.lower():
            problems.append(f"tone: '{word}' not allowed in a {touch['severity']} reminder")
    return problems


def audit(plan: list[dict], touches: list[dict], prior_contact: dict[str, date | None], as_of: date) -> list[str]:
    """Hard guardrail check over a finished run. Raises nothing; returns violations."""
    v = []
    disputed = {r["invoice_id"] for r in plan if r["action"] == "hold_dispute"}
    seen = set()
    for t in touches:
        if t["customer_id"] in seen:
            v.append(f"{t['customer_id']}: more than one touch")
        seen.add(t["customer_id"])
        if set(t["invoice_ids"]) & disputed:
            v.append(f"{t['touch_id']}: includes disputed invoice")
        last = prior_contact.get(t["customer_id"])
        if last and (as_of - last).days < COOLDOWN_DAYS:
            v.append(f"{t['touch_id']}: inside {COOLDOWN_DAYS}-day cooldown")
    return v
