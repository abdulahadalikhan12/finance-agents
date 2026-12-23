"""Check page citations on extracted invoice fields and optionally grade the results."""

import argparse
import json
import re
from decimal import Decimal
from pathlib import Path


LABELS = {"invoice_number": "Invoice No", "purchase_order": "Purchase Order", "total_due": "Total Due"}
FIELD_BY_LABEL = {label.casefold(): field for field, label in LABELS.items()}
SOURCE_LINE = re.compile(r"^\s*(Invoice No|Purchase Order|Total Due)\s*:\s*(.*?)\s*$", re.IGNORECASE)
REFERENCE = re.compile(r"[A-Z0-9][A-Z0-9._/-]*", re.ASCII)
MONEY = re.compile(r"([A-Z]{3})\s+([0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(\.[0-9]{1,2})?", re.ASCII)


def canonical(field, value):
    if not isinstance(value, str) or not value.isascii():
        raise ValueError(f"{field}: expected an ASCII string")
    value = value.strip().upper()
    if field == "total_due":
        match = MONEY.fullmatch(value)
        if match:
            currency, whole, decimal = match.groups()
            amount = Decimal(whole.replace(",", "") + (decimal or ""))
            return f"{currency} {amount:.2f}"
    elif REFERENCE.fullmatch(value):
        return value
    raise ValueError(f"{field}: invalid value {value!r}")


def extract_observations(pages):
    observations = {field: [] for field in LABELS}
    for page, text in enumerate(pages, start=1):
        for line in text.splitlines():
            match = SOURCE_LINE.fullmatch(line)
            if not match:
                continue
            label, raw_value = match.groups()
            field = FIELD_BY_LABEL[label.casefold()]
            try:
                value = canonical(field, raw_value)
            except ValueError:
                value = None
            observations[field].append({"page": page, "line": line.strip(), "value": value})
    return observations


def check_field(field, claim, evidence, page_count):
    if claim is None:
        return {"decision": "abstain", "reason": "missing_claim", "evidence": evidence}

    if not isinstance(claim, dict) or set(claim) != {"value", "page"}:
        return {"decision": "abstain", "reason": "invalid_claim", "evidence": evidence}
    page = claim["page"]
    result = {"decision": "abstain", "cited_page": page, "evidence": evidence}
    try:
        value = canonical(field, claim["value"])
    except ValueError:
        return {**result, "reason": "invalid_claim_value"}

    observed_values = {item["value"] for item in evidence}
    if len(observed_values - {None}) > 1:
        return {**result, "reason": "conflicting_source_values"}
    if None in observed_values:
        return {**result, "reason": "unreadable_source_value"}
    if type(page) is not int or not 1 <= page <= page_count:
        return {**result, "reason": "invalid_page"}
    if not any(item["page"] == page and item["value"] == value for item in evidence):
        return {**result, "reason": "claim_not_supported_on_page"}
    return {**result, "decision": "accept", "value": value}


def review(documents, predictions):
    if not documents:
        raise ValueError("documents must contain at least one invoice packet")
    if predictions.keys() - documents.keys():
        raise ValueError("predictions contain unknown packet IDs")

    results = {}
    for packet_id, pages in documents.items():
        if not isinstance(pages, list) or not pages or not all(isinstance(page, str) for page in pages):
            raise ValueError(f"{packet_id}: expected a nonempty array of page text")
        claims = predictions.get(packet_id, {})
        if not isinstance(claims, dict) or claims.keys() - LABELS.keys():
            raise ValueError(f"{packet_id}: expected an object of recognized invoice fields")

        observations = extract_observations(pages)
        fields = {
            field: check_field(field, claims.get(field), observations[field], len(pages))
            for field in LABELS
        }
        supported = all(item["decision"] == "accept" for item in fields.values())
        status = "evidence_supported" if supported else "needs_review"
        results[packet_id] = {"status": status, "fields": fields}
    return results


def grade(results, answer_key):
    if results.keys() != answer_key.keys():
        raise ValueError("answer key and results must contain the same packet IDs")

    correct_values = correct_abstentions = missed_values = incorrect_accepts = 0
    disagreements = []
    for packet_id, result in results.items():
        expected_fields = answer_key[packet_id]
        if not isinstance(expected_fields, dict) or expected_fields.keys() != LABELS.keys():
            raise ValueError(f"{packet_id}: answer key must label every required field")
        for field, check in result["fields"].items():
            key_value = expected_fields[field]
            expected = None if key_value is None else canonical(field, key_value)
            actual = check.get("value")
            if actual == expected:
                correct_abstentions += expected is None
                correct_values += expected is not None
                continue
            missed_values += actual is None
            incorrect_accepts += actual is not None
            disagreements.append({"packet_id": packet_id, "field": field, "expected": expected, "actual": actual})

    total = len(results) * len(LABELS)
    accepted = correct_values + incorrect_accepts
    return {
        "fields": total,
        "exact_matches": correct_values + correct_abstentions,
        "exact_match_rate": (correct_values + correct_abstentions) / total,
        "coverage": accepted / total,
        "accepted_precision": correct_values / accepted if accepted else None,
        "correct_values": correct_values,
        "correct_abstentions": correct_abstentions,
        "missed_values": missed_values,
        "incorrect_accepts": incorrect_accepts,
        "disagreements": disagreements,
    }


def unique_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError(f"duplicate JSON key: {name}")
        result[name] = value
    return result


def reject_constant(token):
    raise ValueError(f"invalid JSON constant: {token}")


def read_object(path):
    result = json.loads(
        path.read_text(encoding="utf-8"), object_pairs_hook=unique_object, parse_constant=reject_constant
    )
    if not isinstance(result, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("documents", type=Path, help="JSON object of source page arrays keyed by packet ID")
    parser.add_argument("predictions", type=Path, help="JSON object of extractor claims keyed by packet ID")
    parser.add_argument("--answer-key", type=Path, help="Optional independent field labels for evaluation")
    args = parser.parse_args()
    try:
        results = review(read_object(args.documents), read_object(args.predictions))
        output = {"packets": results}
        if args.answer_key:
            output["evaluation"] = grade(results, read_object(args.answer_key))
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(output, indent=2, ensure_ascii=True))


if __name__ == "__main__":
    main()
