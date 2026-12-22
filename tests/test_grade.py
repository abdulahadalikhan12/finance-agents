import pytest

from reconciliation.grade import grade, read_matches


@pytest.fixture
def answer_key():
    return {"A": frozenset({"I1"}), "B": frozenset({"I2", "I3"}), "C": frozenset()}


def test_complete_correct_run_passes(answer_key):
    candidate = {"A": frozenset({"I1"}), "B": frozenset({"I3", "I2"})}
    result = grade(answer_key, candidate, 0.8)
    assert result["passed"]
    assert result["coverage"] == 1
    assert result["correctly_unmatched"] == 1


def test_abstention_counts_against_coverage(answer_key):
    result = grade(answer_key, {}, 0.8)
    assert result["abstained_payable"] == 2
    assert result["coverage"] == 0
    assert not result["passed"]


def test_partial_invoice_set_is_wrong(answer_key):
    result = grade(answer_key, {"A": frozenset({"I1"}), "B": frozenset({"I2"})}, 0.5)
    assert result["coverage"] == 0.5
    assert result["wrong_lines"] == ["B"]
    assert not result["passed"]


def test_nonpayment_claim_and_unknown_line_fail(answer_key):
    candidate = {**answer_key, "C": frozenset({"I1"}), "outside-benchmark": frozenset()}
    result = grade(answer_key, candidate, 0.8)
    assert result["coverage"] == 1
    assert result["wrong_lines"] == ["C"]
    assert result["unknown_lines"] == ["outside-benchmark"]
    assert not result["passed"]


@pytest.mark.parametrize("rows", ["A,I1\nA,I2\n", "A,I1;I1\n"])
def test_repeated_identifiers_are_invalid(tmp_path, rows):
    path = tmp_path / "matches.csv"
    path.write_text("line_id,invoice_ids\n" + rows, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        read_matches(path)
