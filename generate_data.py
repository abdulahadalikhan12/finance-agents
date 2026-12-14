"""Generate a synthetic but realistic AR ledger and bank statement.

Writes to data/: customers.csv, payment_history.csv, invoices.csv,
contacts.csv, bank_statement.csv and bank_truth.csv (the ground truth used
only to score the reconciliation, never read by the matcher).

    python generate_data.py --seed 7
"""
import argparse
import csv
import random
from datetime import date, timedelta
from pathlib import Path

AS_OF = date(2026, 12, 1)
PREFIXES = [
    "Nordvik", "Lumen", "Brightwater", "Kauri", "Halden", "Fjordline", "Solberg", "Marais",
    "Tasman", "Ekholm", "Rivoli", "Harbourside", "Vasa", "Kowhai", "Beaumont", "Lindqvist",
    "Ostara", "Pohutu", "Clairval", "Sundby", "Westgate", "Arkona", "Montclair", "Strand",
    "Tidewater", "Valence", "Aroha", "Granholm", "Bellecour", "Skagen", "Ironbark", "Loire",
    "Mistral", "Ruapehu", "Hallberg", "Corvette", "Seabrook", "Viken", "Orsay", "Kestrel",
]
TRADES = ["Logistik", "Bygg", "Studio", "Foods", "Systems", "Partners", "Freight", "Interiors",
          "Analytics", "Medical", "Retail", "Energy"]
COUNTRY_SUFFIX = {"SE": "AB", "FR": "SAS", "NZ": "Ltd", "DE": "GmbH", "FI": "Oy", "NL": "BV"}
NOISE_PAYERS = [("Skatteverket", "Skatteaterbaering"), ("Stripe Payments Europe", "STRIPE PAYOUT"),
                ("Bank interest", "INTEREST Q4"), ("Unknown sender", "TRANSFER"),
                ("Amex Merchant Services", "SETTLEMENT"), ("Insurance Refund Co", "Claim 55821")]


def payer_variant(name: str, rng: random.Random) -> str:
    """How a customer's name tends to show up on a bank statement."""
    words = name.split()
    base = " ".join(words[:-1])  # drop legal suffix
    choice = rng.random()
    if choice < 0.35:
        return name.upper()
    if choice < 0.6:
        return base.upper()
    if choice < 0.8:
        return words[0].upper() + " " + words[-1].upper()
    i = rng.randrange(1, len(base) - 1)  # one-character typo
    return (base[:i] + base[i + 1:]).upper()


def ref_variant(inv_id: str, rng: random.Random) -> str:
    num = inv_id.split("-")[1]
    return rng.choice([f"INV-{num}", f"Invoice INV-{num}", f"INV{num}", f"inv {num} payment",
                       f"Faktura INV-{num}", f"INV-{num.replace('0', 'O', 1)}"])


def generate(seed: int, out: Path) -> None:
    rng = random.Random(seed)
    out.mkdir(parents=True, exist_ok=True)

    customers = []
    for i, prefix in enumerate(PREFIXES):
        country = rng.choice(list(COUNTRY_SUFFIX))
        customers.append({
            "customer_id": f"C{i + 1:03d}",
            "name": f"{prefix} {rng.choice(TRADES)} {COUNTRY_SUFFIX[country]}",
            "country": country,
            "email": f"accounts@{prefix.lower()}.example",
            "behaviour": rng.choices(["reliable", "slow", "bad"], [0.45, 0.35, 0.2])[0],
            "dispute_rate": round(rng.choice([0.0, 0.0, 0.03, 0.08, 0.2]), 2),
            "retainer": rng.choice([950.0, 1500.0, 2500.0, 4200.0]) if rng.random() < 0.25 else None,
        })

    history = []
    late_mu = {"reliable": (1, 4), "slow": (14, 8), "bad": (38, 18)}
    for c in customers:
        n = 0 if rng.random() < 0.08 else rng.randint(4, 14)  # a few brand-new customers
        for _ in range(n):
            due = AS_OF - timedelta(days=rng.randint(60, 540))
            late = max(0, round(rng.gauss(*late_mu[c["behaviour"]])))
            history.append({"customer_id": c["customer_id"], "due_date": due,
                            "paid_date": due + timedelta(days=late), "days_late": late,
                            "disputed": int(rng.random() < c["dispute_rate"] * 2)})

    weights = [rng.uniform(0.3, 3) for _ in customers]
    owners = [rng.choices(customers, weights)[0] for _ in range(200)]
    invoices = []
    for n, c in enumerate(owners):
        issue = AS_OF - timedelta(days=round(rng.triangular(5, 110, 30)))  # most AR is recent
        amount = c["retainer"] if c["retainer"] and rng.random() < 0.4 else round(min(48000, max(180, rng.lognormvariate(8.3, 0.9))), 2)
        disputed = rng.random() < c["dispute_rate"] * 0.5 + 0.02
        invoices.append({
            "invoice_id": f"INV-{10001 + n}", "customer_id": c["customer_id"], "customer_name": c["name"],
            "email": c["email"], "issue_date": issue, "due_date": issue + timedelta(days=30),
            "amount": f"{amount:.2f}", "amount_open": f"{amount:.2f}", "currency": "EUR",
            "disputed": int(disputed),
            "dispute_reason": rng.choice(["quantity mismatch", "price differs from PO", "goods damaged"]) if disputed else "",
        })

    contacts = [{"customer_id": c["customer_id"],
                 "last_contacted": AS_OF - timedelta(days=rng.randint(1, 12)) if rng.random() < 0.3 else ""}
                for c in customers]

    # Bank statement: receipts from the last 10 days, built from real invoices plus noise.
    lines, truth = [], []

    def add(payer, memo, cents, inv_ids):
        lid = f"BL{len(lines) + 1:04d}"
        lines.append({"line_id": lid, "date": AS_OF - timedelta(days=rng.randint(0, 10)),
                      "amount": f"{cents / 100:.2f}", "payer_name": payer, "memo": memo})
        truth.append({"line_id": lid, "invoice_ids": ";".join(inv_ids)})

    by_cust = {}
    for inv in invoices:
        if not inv["disputed"]:
            by_cust.setdefault(inv["customer_id"], []).append(inv)
    names = {c["customer_id"]: c["name"] for c in customers}
    for cid, invs in by_cust.items():
        rng.shuffle(invs)
        paying = invs[: round(len(invs) * rng.uniform(0.3, 0.8))]
        while paying:
            r = rng.random()
            cents = lambda i: round(float(i["amount"]) * 100)
            if len(paying) >= 2 and r < 0.18:
                group = [paying.pop() for _ in range(rng.randint(2, min(4, len(paying))))]
                memo = " ".join(ref_variant(g["invoice_id"], rng) for g in group) if rng.random() < 0.5 else "PAYMENT"
                add(payer_variant(names[cid], rng), memo, sum(cents(g) for g in group), [g["invoice_id"] for g in group])
            elif r < 0.30:
                inv = paying.pop()
                add(payer_variant(names[cid], rng), ref_variant(inv["invoice_id"], rng),
                    round(cents(inv) * rng.uniform(0.3, 0.7)), [inv["invoice_id"]])
            elif r < 0.52:
                inv = paying.pop()
                add(payer_variant(names[cid], rng), rng.choice(["PAYMENT", "", "Betalning", "Virement"]),
                    cents(inv), [inv["invoice_id"]])
            else:
                inv = paying.pop()
                add(payer_variant(names[cid], rng), ref_variant(inv["invoice_id"], rng), cents(inv), [inv["invoice_id"]])
    for _ in range(10):
        payer, memo = rng.choice(NOISE_PAYERS)
        add(payer, memo, rng.randint(1500, 900000), [])

    order = sorted(range(len(lines)), key=lambda k: (lines[k]["date"], lines[k]["line_id"]))
    write(out / "customers.csv", [{k: v for k, v in c.items() if k not in ("behaviour", "dispute_rate", "retainer")} for c in customers])
    write(out / "payment_history.csv", history)
    write(out / "invoices.csv", invoices)
    write(out / "contacts.csv", contacts)
    write(out / "bank_statement.csv", [lines[k] for k in order])
    write(out / "bank_truth.csv", [truth[k] for k in order])
    print(f"{len(customers)} customers, {len(invoices)} invoices, {len(history)} history rows, "
          f"{len(lines)} bank lines -> {out}/")


def write(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", type=Path, default=Path("data"))
    args = ap.parse_args()
    generate(args.seed, args.out)
