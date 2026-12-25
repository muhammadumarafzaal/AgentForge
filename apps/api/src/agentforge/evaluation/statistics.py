"""Statistics that keep a comparison honest about how much its data can show."""

import random
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from statistics import fmean

# With five pairs even a unanimous difference happens by chance in more than 5 % of cases.
MIN_PAIRS = 6
_CONFIDENCE = 0.95
_RESAMPLES = 2000
_TOLERANCE = 1e-9


class Verdict(StrEnum):
    IMPROVED = "improved"
    REGRESSED = "regressed"
    # The interval includes zero, so the difference may be chance.
    INCONCLUSIVE = "inconclusive"
    TOO_FEW = "too_few"
    # Mock output says nothing about quality.
    MOCK = "mock"


@dataclass(frozen=True)
class PairedDifference:
    pairs: int
    baseline_mean: float | None
    candidate_mean: float | None
    difference: float | None
    # The 95 % confidence interval of the mean difference.
    interval: tuple[float, float] | None
    improved: int
    regressed: int
    unchanged: int
    verdict: Verdict


def bootstrap_interval(differences: Sequence[float]) -> tuple[float, float]:
    """A percentile bootstrap over the examples. Seeded, so the same data gives the same answer."""
    # Not used for anything secret.
    generator = random.Random(0)  # noqa: S311
    size = len(differences)
    means = sorted(sum(generator.choices(differences, k=size)) / size for _ in range(_RESAMPLES))
    tail = (1 - _CONFIDENCE) / 2
    low = means[round(tail * (_RESAMPLES - 1))]
    high = means[round((1 - tail) * (_RESAMPLES - 1))]
    return low, high


def compare(
    pairs: Sequence[tuple[float, float]], *, higher_is_better: bool, is_mock: bool
) -> PairedDifference:
    """Compare two values for each example: the baseline and the candidate."""
    differences = [candidate - baseline for baseline, candidate in pairs]
    better = [d if higher_is_better else -d for d in differences]
    improved = sum(d > _TOLERANCE for d in better)
    regressed = sum(d < -_TOLERANCE for d in better)
    interval = bootstrap_interval(differences) if len(pairs) >= MIN_PAIRS else None
    if is_mock:
        verdict = Verdict.MOCK
    elif interval is None:
        verdict = Verdict.TOO_FEW
    elif interval[0] <= 0 <= interval[1]:
        verdict = Verdict.INCONCLUSIVE
    else:
        up = interval[0] > 0
        verdict = Verdict.IMPROVED if up is higher_is_better else Verdict.REGRESSED
    return PairedDifference(
        pairs=len(pairs),
        baseline_mean=fmean(b for b, _ in pairs) if pairs else None,
        candidate_mean=fmean(c for _, c in pairs) if pairs else None,
        difference=fmean(differences) if pairs else None,
        interval=interval,
        improved=improved,
        regressed=regressed,
        unchanged=len(pairs) - improved - regressed,
        verdict=verdict,
    )


@dataclass(frozen=True)
class Agreement:
    """How a judge's ratings relate to those people gave for the same answers."""

    ratings: int
    exact: float
    within_one: float
    # Positive when the judge is more generous than people.
    bias: float


def agreement(pairs: Sequence[tuple[float, float]]) -> Agreement | None:
    """Each pair is a judge's rating and a person's rating."""
    if not pairs:
        return None
    gaps = [judge - person for judge, person in pairs]
    return Agreement(
        ratings=len(pairs),
        exact=fmean(gap == 0 for gap in gaps),
        within_one=fmean(abs(gap) <= 1 for gap in gaps),
        bias=fmean(gaps),
    )
