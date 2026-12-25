"""Averages of an experiment. Each one says how many examples it covers."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from itertools import batched
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import ColumnElement, Float, Select, case, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.evaluation.evaluators import (
    COMPLETED,
    COST,
    LATENCY,
    RUN_METRICS,
    TOKENS,
    Metric,
    metrics_of,
    parse_config,
)
from agentforge.evaluation.statistics import Agreement, PairedDifference, agreement, compare
from agentforge.knowledge.embedding import embedding_usage
from agentforge.models import (
    AgentRun,
    CallStatus,
    EmbeddingInvocation,
    EvaluationScore,
    Evaluator,
    EvaluatorVersion,
    Experiment,
    ExperimentEvaluator,
    ExperimentResult,
    HumanRating,
    ModelInvocation,
    ResultStatus,
    RunStatus,
    ScoreStatus,
)

RATING_METRIC = "rating"


@dataclass(frozen=True)
class Column:
    """One metric of an experiment. The evaluator is None for what every run reports."""

    metric: Metric
    evaluator_version_id: UUID | None = None
    evaluator_name: str | None = None

    @property
    def key(self) -> str:
        return f"{self.evaluator_version_id or 'run'}:{self.metric.key}"


@dataclass(frozen=True)
class Average:
    column: Column
    variant_id: UUID
    # None when nothing was scored.
    mean: float | None
    scored: int
    # Examples that do not say what the evaluator needs. They are not missing.
    not_applicable: int
    total: int
    is_mock: bool

    @property
    def missing(self) -> int:
        """Examples without a value because the agent or the evaluator failed, or is not done."""
        return self.total - self.scored - self.not_applicable


class Threshold(BaseModel):
    """A limit for one average. Every agent version of the experiment has to keep it."""

    model_config = ConfigDict(extra="forbid")

    # None for a metric that every run reports.
    evaluator_version_id: UUID | None = None
    metric: Annotated[str, StringConstraints(min_length=1, max_length=40)]
    min: float | None = Field(default=None, allow_inf_nan=False)
    max: float | None = Field(default=None, allow_inf_nan=False)
    # The share of applicable examples that must have a value. An average that leaves out failed
    # examples would otherwise pass on the strength of the others.
    min_coverage: float = Field(default=1, ge=0, le=1)

    @model_validator(mode="after")
    def _limited(self) -> "Threshold":
        if self.min is None and self.max is None:
            raise ValueError("Set a minimum or a maximum")
        return self

    def met(self, average: Average) -> bool:
        applicable = average.total - average.not_applicable
        if average.mean is None or average.scored < self.min_coverage * applicable:
            return False
        above = self.min is None or average.mean >= self.min
        return above and (self.max is None or average.mean <= self.max)


async def load_columns(session: AsyncSession, experiment_id: UUID) -> list[Column]:
    rows = await session.execute(
        select(EvaluatorVersion.id, EvaluatorVersion.config, Evaluator.name)
        .join(ExperimentEvaluator, ExperimentEvaluator.evaluator_version_id == EvaluatorVersion.id)
        .join(Evaluator, Evaluator.id == EvaluatorVersion.evaluator_id)
        .where(ExperimentEvaluator.experiment_id == experiment_id)
        .order_by(ExperimentEvaluator.position)
    )
    return [
        *(Column(metric) for metric in RUN_METRICS),
        *(
            Column(metric, version_id, name)
            for version_id, config, name in rows
            for metric in metrics_of(parse_config(config))
        ),
    ]


_SUCCEEDED = ExperimentResult.status == ResultStatus.SUCCEEDED
_NOT_COMPLETED = ExperimentResult.status.in_([ResultStatus.FAILED, ResultStatus.NEEDS_APPROVAL])
_DURATION_MS = func.extract("epoch", AgentRun.finished_at - AgentRun.started_at) * 1000
# NULL where there is no value. A failed run may have been fast and cheap only because it failed.
_RUN_VALUES: dict[Metric, ColumnElement[float | None]] = {
    COMPLETED: case((_SUCCEEDED, 1.0), (_NOT_COMPLETED, 0.0)),
    LATENCY: case((_SUCCEEDED, cast(_DURATION_MS, Float))),
    TOKENS: case((_SUCCEEDED, cast(AgentRun.input_tokens + AgentRun.output_tokens, Float))),
    COST: case((_SUCCEEDED, cast(AgentRun.cost_usd, Float))),
}


async def averages(
    session: AsyncSession, experiment_id: UUID, columns: Sequence[Column]
) -> list[Average]:
    """The average of every column for every agent version."""
    found: dict[tuple[UUID, str], tuple[int, int, float | None, bool]] = {}
    totals: dict[UUID, int] = {}
    of_experiment = ExperimentResult.experiment_id == experiment_id
    values = [
        column for value in _RUN_VALUES.values() for column in (func.count(value), func.avg(value))
    ]
    for variant_id, total, is_mock, *measured in await session.execute(
        select(
            ExperimentResult.variant_id,
            func.count(),
            func.coalesce(func.bool_or(AgentRun.is_mock), False),
            *values,
        )
        .outerjoin(AgentRun, AgentRun.id == ExperimentResult.run_id)
        .where(of_experiment)
        .group_by(ExperimentResult.variant_id)
    ):
        totals[variant_id] = total
        for metric, (scored, mean) in zip(_RUN_VALUES, batched(measured, 2), strict=True):
            found[variant_id, Column(metric).key] = (scored, 0, mean, is_mock)
    for variant_id, version_id, key, scored, not_applicable, mean, is_mock in await session.execute(
        select(
            ExperimentResult.variant_id,
            EvaluationScore.evaluator_version_id,
            EvaluationScore.metric,
            func.count(EvaluationScore.value),
            func.count().filter(EvaluationScore.status == ScoreStatus.NOT_APPLICABLE),
            func.avg(EvaluationScore.value),
            func.bool_or(EvaluationScore.is_mock),
        )
        .join(ExperimentResult, ExperimentResult.id == EvaluationScore.result_id)
        .where(of_experiment)
        .group_by(
            ExperimentResult.variant_id,
            EvaluationScore.evaluator_version_id,
            EvaluationScore.metric,
        )
    ):
        found[variant_id, f"{version_id}:{key}"] = (scored, not_applicable, mean, is_mock)
    result = []
    for variant_id, total in totals.items():
        for column in columns:
            scored, not_applicable, mean, is_mock = found.get(
                (variant_id, column.key), (0, 0, None, False)
            )
            result.append(Average(column, variant_id, mean, scored, not_applicable, total, is_mock))
    return result


@dataclass(frozen=True)
class ThresholdResult:
    threshold: Threshold
    average: Average
    met: bool


def check_gate(gate: Sequence[Threshold], found: Sequence[Average]) -> list[ThresholdResult]:
    return [
        ThresholdResult(threshold, average, threshold.met(average))
        for threshold in gate
        for average in found
        if average.column.metric.key == threshold.metric
        and average.column.evaluator_version_id == threshold.evaluator_version_id
    ]


async def gate_verdict(session: AsyncSession, experiment_id: UUID) -> bool | None:
    """Whether every agent version keeps every threshold, or None without thresholds."""
    experiment = await session.get_one(Experiment, experiment_id)
    if not experiment.gate:
        return None
    found = await averages(session, experiment_id, await load_columns(session, experiment_id))
    gate = [Threshold.model_validate(threshold) for threshold in experiment.gate]
    return all(check.met for check in check_gate(gate, found))


async def load_values(session: AsyncSession, variant_id: UUID) -> dict[UUID, dict[str, float]]:
    """Every value of one agent version, by example and column."""
    of_variant = ExperimentResult.variant_id == variant_id
    values: dict[UUID, dict[str, float]] = {}
    for example_id, *measured in await session.execute(
        select(ExperimentResult.example_id, *_RUN_VALUES.values())
        .outerjoin(AgentRun, AgentRun.id == ExperimentResult.run_id)
        .where(of_variant)
    ):
        values[example_id] = {
            Column(metric).key: float(value)
            for metric, value in zip(_RUN_VALUES, measured, strict=True)
            if value is not None
        }
    for example_id, version_id, key, value in await session.execute(
        select(
            ExperimentResult.example_id,
            EvaluationScore.evaluator_version_id,
            EvaluationScore.metric,
            EvaluationScore.value,
        )
        .join(ExperimentResult, ExperimentResult.id == EvaluationScore.result_id)
        .where(of_variant)
    ):
        if value is not None:
            values[example_id][f"{version_id}:{key}"] = value
    return values


def compare_columns(
    columns: Sequence[Column],
    baseline: dict[UUID, dict[str, float]],
    candidate: dict[UUID, dict[str, float]],
    mock_columns: set[str],
) -> list[tuple[Column, PairedDifference]]:
    """Compare only examples that have a value on both sides."""
    return [
        (
            column,
            compare(
                [
                    (values[column.key], candidate[example_id][column.key])
                    for example_id, values in baseline.items()
                    if column.key in values and column.key in candidate.get(example_id, {})
                ],
                higher_is_better=column.metric.higher_is_better,
                is_mock=column.key in mock_columns,
            ),
        )
        for column in columns
    ]


async def judge_agreement(
    session: AsyncSession, experiment_id: UUID
) -> dict[UUID, tuple[Agreement, bool]]:
    """For each judge, how its ratings relate to those of people, and whether it was the mock."""
    pairs: dict[UUID, list[tuple[float, float]]] = {}
    mock: set[UUID] = set()
    for version_id, judged, rating, is_mock in await session.execute(
        select(
            EvaluationScore.evaluator_version_id,
            EvaluationScore.value,
            HumanRating.rating,
            EvaluationScore.is_mock,
        )
        .join(ExperimentResult, ExperimentResult.id == EvaluationScore.result_id)
        .join(HumanRating, HumanRating.result_id == ExperimentResult.id)
        .where(
            ExperimentResult.experiment_id == experiment_id,
            EvaluationScore.metric == RATING_METRIC,
        )
    ):
        if judged is None:
            continue
        pairs.setdefault(version_id, []).append((judged, float(rating)))
        if is_mock:
            mock.add(version_id)
    return {
        version_id: (found, version_id in mock)
        for version_id, rated in pairs.items()
        if (found := agreement(rated))
    }


async def runs_cost(session: AsyncSession, experiment_id: UUID) -> Decimal | None:
    """What all agent runs cost, repeated ones included. None when any part is unknown."""
    used = or_(
        AgentRun.status == RunStatus.SUCCEEDED, AgentRun.input_tokens + AgentRun.output_tokens > 0
    )
    cost, unknown = (
        await session.execute(
            select(
                func.coalesce(func.sum(AgentRun.cost_usd), 0),
                func.count().filter(AgentRun.cost_usd.is_(None), used),
            ).where(AgentRun.experiment_id == experiment_id)
        )
    ).one()
    return None if unknown else cost


async def evaluation_cost(session: AsyncSession, results: Select[UUID]) -> Decimal | None:
    """What judges and embeddings cost for these results. None when any part is unknown."""
    used = or_(
        ModelInvocation.status == CallStatus.SUCCEEDED,
        ModelInvocation.input_tokens + ModelInvocation.output_tokens > 0,
    )
    cost, unknown = (
        await session.execute(
            select(
                func.coalesce(func.sum(ModelInvocation.cost_usd), 0),
                func.count().filter(ModelInvocation.cost_usd.is_(None), used),
            ).where(ModelInvocation.experiment_result_id.in_(results))
        )
    ).one()
    embeddings, _ = await embedding_usage(
        session, EmbeddingInvocation.experiment_result_id.in_(results)
    )
    return None if unknown or embeddings is None else cost + embeddings
