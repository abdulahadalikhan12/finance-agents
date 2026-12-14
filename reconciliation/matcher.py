"""Match bank-statement lines to open invoices.

Deterministic rules run first, in this order:
  1. invoice reference(s) in the memo + amount equal to their open balance
  2. single reference + smaller amount            -> partial payment
  3. payer name -> customer, amount equals exactly one open invoice
  4. payer name -> customer, amount equals exactly one combination of 2-4 open invoices
Anything with more than one valid answer is "ambiguous" and goes to the LLM,
which must pick one of the listed candidates with confidence >= 0.8.
Everything else lands in the exceptions queue for a person.
All money is handled in integer cents.
"""
import json
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from itertools import combinations

from llm_client import chat_json

REF_RE = re.compile(r"INV[\s\-#_]*([0-9O]{5})", re.I)
LEGAL_SUFFIXES = {"ab", "sas", "ltd", "limited", "gmbh", "oy", "bv", "as", "sarl", "inc", "pty", "co"}
MAX_COMBO_INVOICES = 12  # cap the subset search per customer
LLM_MIN_CONFIDENCE = 0.8


@dataclass
class Result:
    line_id: str
    status: str  # matched | partial | ambiguous | exception
    rule: str
    invoice_ids: list[str] = field(default_factory=list)
    candidates: list[list[str]] = field(default_factory=list)
    note: str = ""


def extract_refs(memo: str) -> list[str]:
    """'inv 1O023 payment' -> ['INV-10023'] (letter O read as zero)."""
    return [f"INV-{m.upper().replace('O', '0')}" for m in REF_RE.findall(memo or "")]


def norm_name(name: str) -> str:
    tokens = re.sub(r"[^a-z0-9]+", " ", name.lower()).split()
    return " ".join(t for t in tokens if t not in LEGAL_SUFFIXES)


def resolve_customer(payer: str, customers: dict[str, str]) -> str | None:
    """Fuzzy-match a bank payer name to exactly one customer id, else None."""
    p = norm_name(payer)
    if not p:
        return None
    scored = []
    for cid, name in customers.items():
        n = norm_name(name)
        score = SequenceMatcher(None, p, n).ratio()
        if set(p.split()) <= set(n.split()):
            score = max(score, 0.9)  # 'NORDVIK' is contained in 'Nordvik Logistik'
        scored.append((score, cid))
    scored.sort(reverse=True)
    best = scored[0]
    runner_up = scored[1][0] if len(scored) > 1 else 0
    if best[0] >= 0.82 and best[0] - runner_up >= 0.05:
        return best[1]
    return None


def match_line(line: dict, ledger: dict[str, int], invoices: dict[str, dict], customers: dict[str, str]) -> Result:
    """Pure function: decide what a line pays given current open balances (cents)."""
    lid, cents = line["line_id"], line["cents"]
    refs = list(dict.fromkeys(extract_refs(line["memo"])))
    if refs:
        unknown = [r for r in refs if r not in invoices]
        if unknown:
            return Result(lid, "exception", "reference", note=f"reference not found: {', '.join(unknown)}")
        closed = [r for r in refs if ledger[r] == 0]
        if closed:
            return Result(lid, "exception", "reference", note=f"already settled: {', '.join(closed)}")
        open_sum = sum(ledger[r] for r in refs)
        if cents == open_sum:
            return Result(lid, "matched", "reference+amount", refs)
        if len(refs) == 1 and cents < open_sum:
            return Result(lid, "partial", "reference, partial amount", refs)
        return Result(lid, "exception", "reference", refs,
                      note=f"amount {cents / 100:.2f} != open {open_sum / 100:.2f}")

    cid = resolve_customer(line["payer_name"], customers)
    if cid is None:
        return Result(lid, "exception", "payer", note=f"payer not recognised: {line['payer_name']}")
    open_invs = sorted(i for i, inv in invoices.items() if inv["customer_id"] == cid and ledger[i] > 0)
    singles = [[i] for i in open_invs if ledger[i] == cents]
    if len(singles) == 1:
        return Result(lid, "matched", "payer name+amount", singles[0])
    if len(singles) > 1:
        return Result(lid, "ambiguous", "payer name+amount", candidates=singles,
                      note=f"{len(singles)} open invoices of {cents / 100:.2f}")
    pool = open_invs[:MAX_COMBO_INVOICES]
    combos = [list(c) for k in range(2, 5) for c in combinations(pool, k) if sum(ledger[i] for i in c) == cents]
    if len(combos) == 1:
        return Result(lid, "matched", "payer name+invoice combination", combos[0])
    if combos:
        return Result(lid, "ambiguous", "payer name+invoice combination", candidates=combos[:10],
                      note=f"{len(combos)} invoice combinations sum to {cents / 100:.2f}")
    return Result(lid, "exception", "payer name", note=f"customer {cid}: no open invoice or combination equals amount")


def llm_pick(line: dict, result: Result, ledger: dict, invoices: dict) -> Result:
    """Ask the LLM to choose among deterministic candidates. Offline -> exception."""
    options = [
        {"option": n, "invoices": [{"id": i, "open": ledger[i] / 100, "due": invoices[i]["due_date"]} for i in cand]}
        for n, cand in enumerate(result.candidates)
    ]
    reply = chat_json(
        "You reconcile bank receipts to invoices. Pick one option only if the evidence supports it. "
        'Reply with JSON: {"option": <int or null>, "confidence": <0..1>, "reason": "<short>"}',
        json.dumps({"bank_line": {k: line[k] for k in ("date", "amount", "payer_name", "memo")}, "options": options}),
    )
    if reply and isinstance(reply.get("option"), int) and 0 <= reply["option"] < len(result.candidates) \
            and float(reply.get("confidence", 0)) >= LLM_MIN_CONFIDENCE:
        return Result(result.line_id, "matched", "llm", result.candidates[reply["option"]],
                      note=str(reply.get("reason", ""))[:200])
    why = "no LLM configured" if reply is None else "LLM not confident"
    return Result(result.line_id, "exception", result.rule, candidates=result.candidates,
                  note=f"ambiguous ({result.note}); {why}")


def apply(result: Result, line: dict, ledger: dict) -> None:
    if result.status == "matched":
        for i in result.invoice_ids:
            ledger[i] = 0
    elif result.status == "partial":
        ledger[result.invoice_ids[0]] -= line["cents"]


def reconcile(lines: list[dict], invoices: dict[str, dict], customers: dict[str, str]) -> tuple[list[Result], dict]:
    """Two passes: deterministic over every line, then ambiguous ones again (balances may have moved) with LLM fallback."""
    ledger = {i: round(float(inv["amount_open"]) * 100) for i, inv in invoices.items()}
    for line in lines:
        line["cents"] = round(float(line["amount"]) * 100)
    results = {}
    for line in lines:
        res = match_line(line, ledger, invoices, customers)
        apply(res, line, ledger)
        results[line["line_id"]] = res
    for line in lines:
        if results[line["line_id"]].status == "ambiguous":
            res = match_line(line, ledger, invoices, customers)
            if res.status == "ambiguous":
                res = llm_pick(line, res, ledger, invoices)
            apply(res, line, ledger)
            results[line["line_id"]] = res
    return [results[l["line_id"]] for l in lines], ledger
