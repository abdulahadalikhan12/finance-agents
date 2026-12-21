import json
from pathlib import Path

import pytest

from evidence_review import review


EXAMPLES = Path(__file__).resolve().parents[1] / "samples" / "business-evidence.json"


@pytest.mark.parametrize(
    ("case_index", "expected_status", "reasons", "conflicting_ids"),
    [
        (0, "evidence_supported", [], []),
        (1, "needs_review", ["invalid_citation", "no_supporting_citation"], []),
        (2, "needs_review", ["conflicting_evidence"], ["document-c-id"]),
    ],
)
def test_review_example(case_index, expected_status, reasons, conflicting_ids):
    case = json.loads(EXAMPLES.read_text(encoding="utf-8"))[case_index]
    result = review(case)
    assert result["status"] == expected_status
    assert result["checks"][0]["reasons"] == []
    assert result["checks"][1]["reasons"] == reasons
    assert result["checks"][1]["conflicting_ids"] == conflicting_ids


def test_empty_claims_never_return_supported():
    result = review({"case_id": "empty", "entity_id": "sample-d", "claims": [], "sources": []})
    assert result["status"] == "needs_review"
    assert all(check["reasons"] == ["missing_claim"] for check in result["checks"])
