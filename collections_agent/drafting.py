"""Reminder drafting: LLM first, checked by guardrails, template if the LLM is
missing or its draft fails a check."""
from llm_client import chat

from .policy import check_email

TONE = {"reliable": "warm", "new": "neutral", "slow": "neutral", "at_risk": "formal"}
TONE_GUIDE = {
    "warm": "Friendly and brief. Assume it is an oversight. Thank them for the relationship.",
    "neutral": "Polite and direct. State what is overdue and ask for a payment date.",
    "formal": "Formal and clear. State amounts and days overdue, ask for payment or a payment date within 5 business days.",
}
OPENERS = {
    ("warm", "gentle"): "Hope all is well. A quick note that the invoice(s) below have passed their due date - probably just slipped through.",
    ("warm", "firm"): "Following up on the invoice(s) below, which are now overdue.",
    ("neutral", "gentle"): "Our records show the invoice(s) below are past due.",
    ("neutral", "firm"): "The invoice(s) below remain unpaid past their due date.",
    ("formal", "gentle"): "Our records show the following invoice(s) are past due.",
    ("formal", "firm"): "The following invoice(s) remain unpaid past their due date. Please treat this as a priority.",
}
CLOSERS = {
    "gentle": "If payment is already on its way, please ignore this note. Otherwise, could you let us know when we can expect it?",
    "firm": "Please arrange payment, or reply with a firm payment date, within 5 business days. If there is a problem with any of these invoices, reply and we will look into it.",
}


def invoice_lines(rows: list[dict]) -> str:
    return "\n".join(f"- {r['invoice_id']}: EUR {float(r['amount_open']):,.2f}, due {r['due_date']} "
                     f"({r['days_overdue']} days overdue)" for r in rows)


def template(touch: dict, customer: dict, rows: list[dict]) -> tuple[str, str]:
    tone = TONE[touch["segment"]]
    total = sum(float(r["amount_open"]) for r in rows)
    subject = ("Reminder" if touch["severity"] == "gentle" else "Overdue") + f": EUR {total:,.2f} outstanding"
    body = (f"Hello {customer['name']} accounts team,\n\n{OPENERS[(tone, touch['severity'])]}\n\n"
            f"{invoice_lines(rows)}\n\nTotal outstanding: EUR {total:,.2f}\n\n{CLOSERS[touch['severity']]}\n\n"
            "Kind regards,\nAccounts Receivable")
    return subject, body


def draft(touch: dict, customer: dict, rows: list[dict], disputed_ids: set[str]) -> dict:
    tone = TONE[touch["segment"]]
    text = chat(
        "You write accounts-receivable reminder emails for a B2B supplier. Never threaten, never invent "
        "fees or legal steps, mention only the invoices given. First line: 'Subject: ...'.",
        f"Customer: {customer['name']}\nTone: {tone}. {TONE_GUIDE[tone]}\nSeverity: {touch['severity']}\n"
        f"Invoices:\n{invoice_lines(rows)}\nSign off as 'Accounts Receivable'. Under 150 words.",
    )
    if text and text.lower().startswith("subject:"):
        subject, _, body = text.partition("\n")
        subject, body = subject[8:].strip(), body.strip()
        problems = check_email(body, touch, disputed_ids)
        if not problems:
            return {"subject": subject, "body": body, "source": "llm", "rejected": ""}
        rejected = "; ".join(problems)
    else:
        rejected = "" if text is None else "unparseable LLM output"
    subject, body = template(touch, customer, rows)
    return {"subject": subject, "body": body, "source": "template", "rejected": rejected}
