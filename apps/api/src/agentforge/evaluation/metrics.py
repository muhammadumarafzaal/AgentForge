"""Deterministic metrics. None means that a value is undefined, which is not the same as zero."""

import json
import math
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Any, Literal

from agentforge.evaluation.evaluators import ExactMatch


@dataclass(frozen=True)
class Call:
    name: str
    # None for an expected call whose arguments do not matter, and for a call that was not valid.
    arguments: dict[str, Any] | None = None


def _normalize(value: str, config: ExactMatch) -> str:
    if config.ignore_case:
        value = value.casefold()
    if config.ignore_punctuation:
        value = "".join(c for c in value if not unicodedata.category(c).startswith("P"))
    if config.ignore_whitespace:
        value = " ".join(value.split())
    return value


def exact_match(expected: str, actual: str, config: ExactMatch) -> bool:
    return _normalize(expected, config) == _normalize(actual, config)


def missing_values(values: list[str], output: str, *, ignore_case: bool) -> list[str]:
    text = output.casefold() if ignore_case else output
    return [v for v in values if (v.casefold() if ignore_case else v) not in text]


def tool_selection(expected: list[Call], actual: list[Call]) -> tuple[float | None, float | None]:
    """Precision and recall over the names of the tools. How often each was called is left to the
    trajectory."""
    wanted, used = {call.name for call in expected}, {call.name for call in actual}
    if not wanted and not used:
        return 1.0, 1.0
    correct = len(wanted & used)
    return correct / len(used) if used else None, correct / len(wanted) if wanted else None


def _same(expected: Any, actual: Any, *, allow_extra: bool) -> bool:
    """Compare JSON values. 1 equals 1.0, but not true. Extra keys may be allowed in objects."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        keys_fit = (
            expected.keys() <= actual.keys() if allow_extra else expected.keys() == actual.keys()
        )
        return keys_fit and all(
            _same(value, actual[key], allow_extra=allow_extra) for key, value in expected.items()
        )
    if isinstance(expected, list) and isinstance(actual, list):
        return len(expected) == len(actual) and all(
            _same(a, b, allow_extra=allow_extra) for a, b in zip(expected, actual, strict=True)
        )
    if isinstance(expected, bool) or isinstance(actual, bool):
        return expected is actual
    return expected == actual


def unmatched_calls(
    expected: list[Call], actual: list[Call], *, allow_extra: bool
) -> list[Call] | None:
    """The expected calls without a call that has these arguments, or None when no expected call
    names arguments. Each actual call can satisfy one expected call."""
    wanted = [call for call in expected if call.arguments is not None]
    if not wanted:
        return None
    fits = [
        [
            index
            for index, call in enumerate(actual)
            if call.name == want.name
            and _same(want.arguments, call.arguments, allow_extra=allow_extra)
        ]
        for want in wanted
    ]
    taken: dict[int, int] = {}

    def assign(want: int, tried: set[int]) -> bool:
        """Find a call for this one, moving earlier assignments where that helps."""
        for index in fits[want]:
            if index in tried:
                continue
            tried.add(index)
            if index not in taken or assign(taken[index], tried):
                taken[index] = want
                return True
        return False

    return [call for want, call in enumerate(wanted) if not assign(want, set())]


def trajectory_matches(
    expected: list[Call], actual: list[Call], mode: Literal["strict", "unordered", "subset"]
) -> bool:
    wanted, used = [call.name for call in expected], [call.name for call in actual]
    if mode == "strict":
        return wanted == used
    if mode == "unordered":
        return Counter(wanted) == Counter(used)
    return Counter(used) <= Counter(wanted)


@dataclass(frozen=True)
class FoundDocument:
    id: str
    # None when it has been deleted since.
    name: str | None


def retrieval_quality(
    expected: list[str], ranked: list[FoundDocument], k: int
) -> tuple[float, float, float]:
    """Hit rate, reciprocal rank and recall within the first k different documents."""
    top = list({document.id: document for document in ranked}.values())[:k]
    wanted = set(expected)
    first = next(
        (rank for rank, d in enumerate(top, 1) if wanted & {d.id, d.name}),
        None,
    )
    found = wanted & {label for d in top for label in (d.id, d.name)}
    return float(first is not None), 1 / first if first else 0.0, len(found) / len(wanted)


def cosine(a: list[float], b: list[float]) -> float:
    product = math.sumprod(a, b)
    return product / (math.hypot(*a) * math.hypot(*b))


def describe_calls(calls: list[Call]) -> str:
    return ", ".join(
        call.name if call.arguments is None else f"{call.name} {json.dumps(call.arguments)}"
        for call in calls
    )
