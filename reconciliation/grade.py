"""Grade candidate invoice matches against a separate synthetic answer key."""

import argparse
import csv
import json
from collections import Counter
from pathlib import Path


def read_matches(path: Path) -> dict[str, frozenset[str]]:
    rows = {}
    with path.open(newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        if not {"line_id", "invoice_ids"} <= set(reader.fieldnames or []):
            raise ValueError(f"{path.name} requires line_id and invoice_ids columns")
        for row in reader:
            line_id = (row["line_id"] or "").strip()
            if not line_id or line_id in rows:
                raise ValueError(f"{path.name}:{reader.line_num}: missing or duplicate line_id")
            invoice_ids = [item.strip() for item in (row["invoice_ids"] or "").split(";") if item.strip()]
            if len(invoice_ids) != len(set(invoice_ids)):
                raise ValueError(f"{path.name}:{reader.line_num}: duplicate invoice ID")
            rows[line_id] = frozenset(invoice_ids)
    return rows


def grade(answer_key: dict, candidate: dict, minimum_coverage: float) -> dict:
    if not 0 < minimum_coverage <= 1:
        raise ValueError("minimum coverage must be greater than zero and at most one")
    payable_lines = sum(bool(invoices) for invoices in answer_key.values())
    if not payable_lines:
        raise ValueError("the answer key needs at least one payable line")
    unknown_lines = sorted(candidate.keys() - answer_key.keys())

    counts = Counter()
    wrong_lines = []
    for line_id, expected in answer_key.items():
        actual = candidate.get(line_id)
        if not actual:
            counts["abstained_payable" if expected else "correctly_unmatched"] += 1
        elif actual == expected:
            counts["correct_matches"] += 1
        else:
            wrong_lines.append(line_id)

    coverage = counts["correct_matches"] / payable_lines
    return {
        "passed": not wrong_lines and not unknown_lines and coverage >= minimum_coverage,
        "payable_lines": payable_lines,
        "correct_matches": counts["correct_matches"],
        "abstained_payable": counts["abstained_payable"],
        "correctly_unmatched": counts["correctly_unmatched"],
        "wrong_lines": sorted(wrong_lines),
        "unknown_lines": unknown_lines,
        "coverage": coverage,
        "minimum_coverage": minimum_coverage,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("answer_key", type=Path)
    parser.add_argument("candidate_matches", type=Path)
    parser.add_argument("--minimum-coverage", type=float, default=0.8)
    args = parser.parse_args()
    try:
        result = grade(read_matches(args.answer_key), read_matches(args.candidate_matches), args.minimum_coverage)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
