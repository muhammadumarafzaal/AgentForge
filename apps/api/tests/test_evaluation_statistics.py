import pytest

from agentforge.evaluation.statistics import (
    MIN_PAIRS,
    Verdict,
    agreement,
    bootstrap_interval,
    compare,
)


def verdict(pairs, *, higher=True, mock=False):
    return compare(pairs, higher_is_better=higher, is_mock=mock).verdict


def test_counts_and_means_by_hand():
    pairs = [(0, 1), (1, 1), (1, 0), (0, 1), (0, 1), (1, 1), (0, 1), (0, 0)]
    found = compare(pairs, higher_is_better=True, is_mock=False)
    assert (found.improved, found.regressed, found.unchanged, found.pairs) == (4, 1, 3, 8)
    assert (found.baseline_mean, found.candidate_mean) == (3 / 8, 6 / 8)
    assert found.difference == pytest.approx(3 / 8)
    # Four better and one worse is what chance does easily.
    assert found.interval[0] <= 0 <= found.interval[1]
    assert found.verdict is Verdict.INCONCLUSIVE


def test_a_clear_difference_is_named_in_the_direction_of_the_metric():
    faster = [(200 + i, 100 + 2 * i) for i in range(10)]
    slower = [(after, before) for before, after in faster]
    assert verdict(faster, higher=False) is Verdict.IMPROVED
    assert verdict(slower, higher=False) is Verdict.REGRESSED
    assert verdict(faster) is Verdict.REGRESSED
    found = compare(faster, higher_is_better=False, is_mock=False)
    assert (found.improved, found.regressed) == (10, 0)
    assert found.difference == pytest.approx(-95.5)


def test_the_interval_is_close_to_theory_and_repeatable():
    """For 100 differences with a mean of 1 and a standard deviation of 1, the 95 % interval of
    the mean is about 1 ± 0.196."""
    low, high = bootstrap_interval([0.0, 2.0] * 50)
    assert low == pytest.approx(0.804, abs=0.05)
    assert high == pytest.approx(1.196, abs=0.05)
    assert bootstrap_interval([0.0, 2.0] * 50) == (low, high)
    assert bootstrap_interval([0.5] * 6) == (0.5, 0.5)


def test_no_claim_without_enough_or_real_data():
    assert verdict([(0, 1)] * (MIN_PAIRS - 1)) is Verdict.TOO_FEW
    assert verdict([(0, 1)] * MIN_PAIRS) is Verdict.IMPROVED
    assert verdict([(0, 1)] * 50, mock=True) is Verdict.MOCK
    assert verdict([(1, 1)] * 50) is Verdict.INCONCLUSIVE
    nothing = compare([], higher_is_better=True, is_mock=False)
    assert (nothing.pairs, nothing.difference, nothing.interval) == (0, None, None)
    assert nothing.verdict is Verdict.TOO_FEW


def test_rounding_errors_are_not_changes():
    assert compare([(0.3, 0.1 + 0.2)], higher_is_better=True, is_mock=False).unchanged == 1


def test_agreement_of_a_judge_with_people():
    found = agreement([(5, 5), (4, 3), (5, 2), (1, 2)])
    assert (found.ratings, found.exact, found.within_one) == (4, 1 / 4, 3 / 4)
    assert found.bias == pytest.approx(3 / 4)
    assert agreement([]) is None
