"""Every metric against a value worked out by hand."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from agentforge.evaluation.evaluators import ExactMatch, Judge, parse_config
from agentforge.evaluation.metrics import (
    Call,
    FoundDocument,
    cosine,
    exact_match,
    missing_values,
    retrieval_quality,
    tool_selection,
    trajectory_matches,
    unmatched_calls,
)


def named(*names: str) -> list[Call]:
    return [Call(name) for name in names]


@pytest.mark.parametrize(
    ("options", "actual", "matches"),
    [
        ({}, "  Thirty \n days. ", True),
        ({}, "thirty days.", False),
        ({"ignore_whitespace": False}, "Thirty days. ", False),
        ({"ignore_case": True}, "THIRTY DAYS.", True),
        ({"ignore_punctuation": True}, "Thirty, days", True),
        ({"ignore_punctuation": True}, "Thirty+days", False),
        ({}, "", False),
    ],
)
def test_exact_match_normalizes_only_what_was_asked(options, actual, matches):
    assert exact_match("Thirty days.", actual, ExactMatch(**options)) is matches


def test_exact_match_folds_case_beyond_ascii():
    assert exact_match("STRASSE", "straße", ExactMatch(ignore_case=True))


def test_contains_reports_what_is_missing():
    assert missing_values(["30 days", "Refund"], "A refund takes 30 days", ignore_case=True) == []
    assert missing_values(["30 days", "Refund"], "A refund takes 30 days", ignore_case=False) == [
        "Refund"
    ]


@pytest.mark.parametrize(
    ("expected", "actual", "precision", "recall"),
    [
        # Two of three used were right, and two of four wanted were used.
        (("a", "b", "c", "d"), ("a", "b", "x"), 2 / 3, 2 / 4),
        (("a",), ("a", "a", "a"), 1, 1),
        (("a",), ("x",), 0, 0),
        # Using none where none is expected is right. The other two have one undefined side.
        ((), (), 1, 1),
        (("a",), (), None, 0),
        ((), ("x",), 0, None),
    ],
)
def test_tool_selection(expected, actual, precision, recall):
    assert tool_selection(named(*expected), named(*actual)) == (precision, recall)


@pytest.mark.parametrize(
    ("used", "strict", "unordered", "subset"),
    [
        (("search", "search", "send"), True, True, True),
        (("search", "send", "search"), False, True, True),
        (("search",), False, False, True),
        ((), False, False, True),
        (("search", "search", "send", "send"), False, False, False),
        (("search", "delete"), False, False, False),
    ],
)
def test_trajectory_modes(used, strict, unordered, subset):
    expected = named("search", "search", "send")
    found = [
        trajectory_matches(expected, named(*used), mode)
        for mode in ("strict", "unordered", "subset")
    ]
    assert found == [strict, unordered, subset]


class TestArguments:
    def test_each_call_satisfies_one_expected_call(self):
        pay = Call("pay", {"amount": 5})
        assert unmatched_calls([pay, pay], [pay], allow_extra=False) == [pay]
        assert unmatched_calls([pay, pay], [pay, pay], allow_extra=False) == []

    def test_a_vague_expectation_does_not_take_the_only_match_of_an_exact_one(self):
        """The first expected call fits both, the second only one of them."""
        vague, exact = Call("pay", {"to": "Ada"}), Call("pay", {"to": "Ada", "amount": 5})
        actual = [exact, Call("pay", {"to": "Ada", "amount": 9})]
        assert unmatched_calls([vague, exact], actual, allow_extra=True) == []

    @pytest.mark.parametrize(
        ("arguments", "strict", "lenient"),
        [
            ({"n": 1.0, "list": [{"a": True}]}, True, True),
            ({"n": 1, "list": [{"a": True, "b": 2}]}, False, True),
            ({"n": 1, "list": [{"a": True}], "extra": None}, False, True),
            ({"n": True, "list": [{"a": True}]}, False, False),
            ({"n": 1, "list": [{"a": 1}]}, False, False),
            ({"n": 1, "list": [{"a": True}, {}]}, False, False),
            ({"n": 1}, False, False),
        ],
    )
    def test_values_compare_as_json(self, arguments, strict, lenient):
        expected, actual = [Call("t", {"n": 1, "list": [{"a": True}]})], [Call("t", arguments)]
        assert (unmatched_calls(expected, actual, allow_extra=False) == []) is strict
        assert (unmatched_calls(expected, actual, allow_extra=True) == []) is lenient

    def test_undefined_without_expected_arguments(self):
        assert unmatched_calls(named("t"), [Call("t", {"n": 1})], allow_extra=False) is None
        # No arguments at all is something to expect.
        assert unmatched_calls([Call("t", {})], [Call("t", {"n": 1})], allow_extra=False) == [
            Call("t", {})
        ]


class TestRetrieval:
    ranked = [
        FoundDocument("1", "parking.md"),
        # Two passages of one document count as one place in the ranking.
        FoundDocument("1", "parking.md"),
        FoundDocument("2", "refunds.md"),
        FoundDocument("3", None),
    ]

    def test_values_by_hand(self):
        # The first wanted document is second, and two of three wanted ones were found.
        wanted = ["refunds.md", "3", "missing.md"]
        assert retrieval_quality(wanted, self.ranked, 5) == (1, 1 / 2, 2 / 3)
        assert retrieval_quality(wanted, self.ranked, 2) == (1, 1 / 2, 1 / 3)

    def test_nothing_relevant_within_k(self):
        assert retrieval_quality(["refunds.md"], self.ranked, 1) == (0, 0, 0)
        assert retrieval_quality(["refunds.md"], [], 5) == (0, 0, 0)


def test_cosine():
    assert cosine([1, 0], [1, 1]) == pytest.approx(0.70710678)
    assert cosine([3, 4], [-3, -4]) == pytest.approx(-1)


def test_a_judge_needs_a_rubric_only_for_its_own_criterion():
    model = {"provider_id": str(uuid4()), "model": "m"}
    stored = {"type": "judge", "criterion": "custom", "rubric": "Polite?", "model": model}
    assert isinstance(parse_config(stored), Judge)
    for wrong in ({"rubric": " "}, {"criterion": "faithfulness"}, {"criterion": "style"}):
        with pytest.raises(ValidationError):
            parse_config(stored | wrong)
