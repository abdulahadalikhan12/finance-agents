"""python -m reconciliation.run --data data --out samples/reconciliation"""
import argparse
import csv
import json
from collections import Counter
from pathlib import Path

from .matcher import reconcile


def read(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write(path: Path, rows: list[dict], fields: list[str]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def run(data: Path, out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    invoices = {r["invoice_id"]: r for r in read(data / "invoices.csv")}
    customers = {r["customer_id"]: r["name"] for r in read(data / "customers.csv")}
    lines = read(data / "bank_statement.csv")
    results, ledger = reconcile(lines, invoices, customers)

    rows = [{"line_id": r.line_id, "date": l["date"], "amount": l["amount"], "payer_name": l["payer_name"],
             "memo": l["memo"], "status": r.status, "rule": r.rule, "invoice_ids": ";".join(r.invoice_ids),
             "candidates": " | ".join(";".join(c) for c in r.candidates), "note": r.note}
            for r, l in zip(results, lines)]
    fields = list(rows[0])
    write(out / "matches.csv", [r for r in rows if r["status"] != "exception"], fields)
    write(out / "exceptions_queue.csv", [r for r in rows if r["status"] == "exception"], fields)

    # Updated ledger, used as input by the collections agent.
    for inv_id, inv in invoices.items():
        inv["amount_open"] = f"{ledger[inv_id] / 100:.2f}"
    write(out / "invoices_after_reconciliation.csv", list(invoices.values()), list(next(iter(invoices.values()))))

    status = Counter(r.status for r in results)
    auto = status["matched"] + status["partial"]
    summary = {
        "bank_lines": len(lines),
        "auto_matched": auto,
        "full_matches": status["matched"],
        "partial_payments": status["partial"],
        "exceptions": status["exception"],
        "match_rate": round(auto / len(lines), 3),
        "by_rule": dict(Counter(r.rule for r in results if r.status != "exception")),
        "exception_reasons": dict(Counter(r.note.split(":")[0].split(" (")[0] for r in results if r.status == "exception")),
    }
    truth_path = data / "bank_truth.csv"
    if truth_path.exists():  # score against the generator's ground truth
        truth = {t["line_id"]: set(filter(None, t["invoice_ids"].split(";"))) for t in read(truth_path)}
        auto_res = [r for r in results if r.status != "exception"]
        exc = [r for r in results if r.status == "exception"]
        summary["auto_matches_correct"] = sum(set(r.invoice_ids) == truth[r.line_id] for r in auto_res)
        summary["auto_matches_wrong"] = len(auto_res) - summary["auto_matches_correct"]
        summary["exceptions_that_are_not_customer_payments"] = sum(not truth[r.line_id] for r in exc)
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, default=Path("data"))
    ap.add_argument("--out", type=Path, default=Path("samples/reconciliation"))
    a = ap.parse_args()
    print(json.dumps(run(a.data, a.out), indent=2))
