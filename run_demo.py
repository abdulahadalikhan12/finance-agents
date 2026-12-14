"""Reconcile the bank statement, then run the collections agent on what is still open.

python run_demo.py            (writes to samples/)
"""
import json
from datetime import date
from pathlib import Path

from collections_agent.graph import run as run_collections
from llm_client import llm_enabled
from reconciliation.run import run as run_reconciliation

DATA, OUT, AS_OF = Path("data"), Path("samples"), date(2026, 12, 1)

if __name__ == "__main__":
    print(f"LLM: {'on' if llm_enabled() else 'off (template / review-queue fallback)'}")
    recon = run_reconciliation(DATA, OUT / "reconciliation")
    print("reconciliation:", json.dumps(recon, indent=2))
    coll = run_collections(OUT / "reconciliation" / "invoices_after_reconciliation.csv", DATA, OUT / "collections", AS_OF)
    print("collections:", json.dumps(coll, indent=2))
