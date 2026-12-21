"""Check the evidence attached to a synthetic business-verification case."""

import argparse
import json
from pathlib import Path


REQUIRED_FIELDS = ("legal_name", "registration_id")


def normalized(value):
    return " ".join(value.split()).casefold()


def review(case):
    sources = {item["id"]: item for item in case["sources"]}
    if len(sources) != len(case["sources"]):
        raise ValueError(f"{case['case_id']}: duplicate source IDs")

    checks = []
    for field in REQUIRED_FIELDS:
        claims = [claim for claim in case["claims"] if claim["field"] == field]
        if len(claims) != 1:
            reason = "missing_claim" if not claims else "duplicate_claim"
            checks.append({"field": field, "reasons": [reason], "evidence_ids": []})
            continue

        claim = claims[0]
        evidence_ids = sorted(set(claim["evidence_ids"]))
        value = normalized(claim["value"])
        relevant = {
            source_id: normalized(source["value"])
            for source_id, source in sources.items()
            if source["entity_id"] == case["entity_id"] and source["field"] == field
        }
        reasons = []
        if any(source_id not in relevant for source_id in evidence_ids):
            reasons.append("invalid_citation")
        if not value or not any(relevant.get(source_id) == value for source_id in evidence_ids):
            reasons.append("no_supporting_citation")
        conflicting_ids = sorted(source_id for source_id, observed in relevant.items() if observed != value)
        if conflicting_ids:
            reasons.append("conflicting_evidence")
        checks.append({
            "field": field,
            "reasons": reasons,
            "evidence_ids": evidence_ids,
            "conflicting_ids": conflicting_ids,
        })

    return {
        "case_id": case["case_id"],
        "status": "needs_review" if any(check["reasons"] for check in checks) else "evidence_supported",
        "checks": checks,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path, help="JSON array of cases with claims and extracted source observations")
    args = parser.parse_args()
    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    print(json.dumps([review(case) for case in cases], indent=2))


if __name__ == "__main__":
    main()
