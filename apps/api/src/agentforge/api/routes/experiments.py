import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID, uuid4

import structlog
from fastapi import APIRouter, Depends, Response
from sqlalchemy import ColumnElement, Row, Select, func, select
from sqlalchemy.dialects.postgresql import insert
from sse_starlette import EventSourceResponse, ServerSentEvent

from agentforge.api.deps import OrgContext, PageDep, require
from agentforge.api.evaluation_schemas import (
    AgreementOut,
    AverageOut,
    ComparedExampleOut,
    ComparedMetricOut,
    ComparisonOut,
    ComparisonSideOut,
    ExampleOut,
    ExampleResultsOut,
    ExperimentIn,
    ExperimentOut,
    ExperimentResumeIn,
    ExperimentSummaryOut,
    RatingIn,
    RatingOut,
    ResultDetailOut,
    ResultFilter,
    ResultOut,
    ReviewItemOut,
    ScoreOut,
    ThresholdOut,
    VariantOut,
)
from agentforge.api.routes.evaluators import metric_out
from agentforge.api.routes.runs import LastEventId
from agentforge.api.schemas import Page
from agentforge.core.db import session_scope
from agentforge.core.errors import AppError, Conflict, Forbidden, NotFound, Unprocessable
from agentforge.core.permissions import Permission
from agentforge.core.redis import enforce_rate_limit
from agentforge.evaluation.evaluators import LATENCY, RUN_METRICS, metrics_of, parse_config
from agentforge.evaluation.examples import MEDIA_TYPES, FileFormat, write_file
from agentforge.evaluation.runner import (
    ACTIVE,
    CLOSING_EVENTS,
    publish_end,
    reopen_results,
    stalled,
    stop_idle,
)
from agentforge.evaluation.summary import (
    Column,
    Threshold,
    averages,
    check_gate,
    compare_columns,
    evaluation_cost,
    judge_agreement,
    load_columns,
    load_values,
    runs_cost,
)
from agentforge.execution import events
from agentforge.execution.queue import enqueue_experiment
from agentforge.models import (
    Agent,
    AgentRun,
    AgentVersion,
    Dataset,
    DatasetExample,
    DatasetVersion,
    EvaluationScore,
    Evaluator,
    EvaluatorVersion,
    Experiment,
    ExperimentEvaluator,
    ExperimentResult,
    ExperimentStatus,
    ExperimentVariant,
    HumanRating,
    ResultStatus,
    ScoreStatus,
    User,
)
from agentforge.services.access import get_project
from agentforge.services.evaluation import audit, get_experiment, to_example, visible
from agentforge.services.run_privacy import output_hidden, visible_error

log = structlog.get_logger()
router = APIRouter(tags=["evaluation"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
WriteCtx = Annotated[OrgContext, Depends(require(Permission.EVALUATIONS_WRITE))]

MAX_RESULTS = 2000
# Unfinished experiments of one organization, so that it cannot fill the queue of everyone.
MAX_ACTIVE = 5
_PREVIEW = 500


async def _variants(ctx: OrgContext, condition: ColumnElement[bool]) -> dict[UUID, VariantOut]:
    rows = await ctx.session.execute(
        select(ExperimentVariant, Agent.id, Agent.name, AgentVersion.number)
        .join(AgentVersion, AgentVersion.id == ExperimentVariant.agent_version_id)
        .join(Agent, Agent.id == AgentVersion.agent_id)
        .where(condition)
        .order_by(ExperimentVariant.position)
    )
    return {
        variant.id: VariantOut(
            id=variant.id,
            agent_id=agent_id,
            agent_name=agent_name,
            agent_version_id=variant.agent_version_id,
            version=number,
        )
        for variant, agent_id, agent_name, number in rows
    }


async def _summaries(ctx: OrgContext, items: Sequence[Experiment]) -> list[ExperimentSummaryOut]:
    ids = [experiment.id for experiment in items]
    datasets = {
        version_id: (dataset_id, name, number)
        for version_id, dataset_id, name, number in await ctx.session.execute(
            select(DatasetVersion.id, Dataset.id, Dataset.name, DatasetVersion.number)
            .join(Dataset, Dataset.id == DatasetVersion.dataset_id)
            .where(DatasetVersion.id.in_([experiment.dataset_version_id for experiment in items]))
        )
    }
    variants: dict[UUID, list[VariantOut]] = {experiment_id: [] for experiment_id in ids}
    found = await _variants(ctx, ExperimentVariant.experiment_id.in_(ids))
    for variant_id, experiment_id in await ctx.session.execute(
        select(ExperimentVariant.id, ExperimentVariant.experiment_id)
        .where(ExperimentVariant.id.in_(found))
        .order_by(ExperimentVariant.position)
    ):
        variants[experiment_id].append(found[variant_id])
    results: dict[UUID, dict[ResultStatus, int]] = {experiment_id: {} for experiment_id in ids}
    for experiment_id, status, count in await ctx.session.execute(
        select(ExperimentResult.experiment_id, ExperimentResult.status, func.count())
        .where(ExperimentResult.experiment_id.in_(ids))
        .group_by(ExperimentResult.experiment_id, ExperimentResult.status)
    ):
        results[experiment_id][status] = count
    mock_run = (
        select(AgentRun.id)
        .where(AgentRun.experiment_id == Experiment.id, AgentRun.is_mock)
        .exists()
    )
    mock_score = (
        select(EvaluationScore.id)
        .join(ExperimentResult, ExperimentResult.id == EvaluationScore.result_id)
        .where(ExperimentResult.experiment_id == Experiment.id, EvaluationScore.is_mock)
        .exists()
    )
    mock = set(
        await ctx.session.scalars(
            select(Experiment.id).where(Experiment.id.in_(ids), mock_run | mock_score)
        )
    )
    summaries = []
    for experiment in items:
        dataset_id, dataset_name, number = datasets[experiment.dataset_version_id]
        summaries.append(
            ExperimentSummaryOut(
                id=experiment.id,
                project_id=experiment.project_id,
                dataset_id=dataset_id,
                dataset_name=dataset_name,
                dataset_version_id=experiment.dataset_version_id,
                dataset_version=number,
                name=experiment.name,
                status=experiment.status,
                stalled=stalled(experiment),
                passed=experiment.passed,
                is_mock=experiment.id in mock,
                variants=variants[experiment.id],
                total=sum(results[experiment.id].values()),
                results=results[experiment.id],
                created_at=experiment.created_at,
                started_at=experiment.started_at,
                finished_at=experiment.finished_at,
            )
        )
    return summaries


async def _detail(ctx: OrgContext, experiment: Experiment) -> ExperimentOut:
    session = ctx.session
    summary = (await _summaries(ctx, [experiment]))[0]
    columns = await load_columns(session, experiment.id)
    found = await averages(session, experiment.id, columns)
    gate = [Threshold.model_validate(threshold) for threshold in experiment.gate]
    names = {column.evaluator_version_id: column.evaluator_name or "" for column in columns}
    results = select(ExperimentResult.id).where(ExperimentResult.experiment_id == experiment.id)
    return ExperimentOut(
        **summary.model_dump(),
        status_message=experiment.status_message,
        concurrency=experiment.concurrency,
        own=experiment.created_by == ctx.user.id,
        metrics=[metric_out(column) for column in columns],
        averages=[
            AverageOut(
                metric=average.column.key,
                variant_id=average.variant_id,
                mean=average.mean,
                scored=average.scored,
                not_applicable=average.not_applicable,
                missing=average.missing,
                total=average.total,
                is_mock=average.is_mock,
            )
            for average in found
        ],
        gate=[
            ThresholdOut(
                threshold=check.threshold,
                metric=check.average.column.key,
                variant_id=check.average.variant_id,
                met=check.met,
            )
            for check in check_gate(gate, found)
        ],
        agreement=[
            AgreementOut(
                evaluator_version_id=version_id,
                evaluator_name=names[version_id],
                ratings=agreed.ratings,
                exact=agreed.exact,
                within_one=agreed.within_one,
                bias=agreed.bias,
                is_mock=is_mock,
            )
            for version_id, (agreed, is_mock) in (
                await judge_agreement(session, experiment.id)
            ).items()
        ],
        runs_cost_usd=await runs_cost(session, experiment.id),
        evaluation_cost_usd=await evaluation_cost(session, results),
    )


@router.get("/experiments")
async def list_experiments(
    ctx: ReadCtx,
    page: PageDep,
    project_id: UUID | None = None,
    dataset_id: UUID | None = None,
    dataset_version_id: UUID | None = None,
) -> Page[ExperimentSummaryOut]:
    query = visible(ctx, Experiment)
    if project_id:
        query = query.where(Experiment.project_id == project_id)
    if dataset_id:
        versions = select(DatasetVersion.id).where(DatasetVersion.dataset_id == dataset_id)
        query = query.where(Experiment.dataset_version_id.in_(versions))
    if dataset_version_id:
        query = query.where(Experiment.dataset_version_id == dataset_version_id)
    total = await ctx.session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await ctx.session.scalars(
        query.order_by(Experiment.created_at.desc(), Experiment.id)
        .limit(page.limit)
        .offset(page.offset)
    )
    return Page(
        items=await _summaries(ctx, list(rows)),
        total=total or 0,
        limit=page.limit,
        offset=page.offset,
    )


async def _check_versions(ctx: OrgContext, project_id: UUID, body: ExperimentIn) -> None:
    """Everything an experiment uses has to be active and belong to the project of the dataset."""
    agents = await ctx.session.scalars(
        select(AgentVersion.id)
        .join(Agent, Agent.id == AgentVersion.agent_id)
        .where(
            AgentVersion.id.in_(body.agent_version_ids),
            Agent.project_id == project_id,
            Agent.archived_at.is_(None),
        )
    )
    if len(set(body.agent_version_ids)) != len(body.agent_version_ids):
        raise Unprocessable("Choose each agent version only once.")
    if set(body.agent_version_ids) - set(agents):
        raise Unprocessable(
            "An agent version does not exist in the project of the dataset, or its agent is "
            "archived.",
            code="unknown_agent_version",
        )
    evaluators = list(
        await ctx.session.execute(
            select(EvaluatorVersion.id, EvaluatorVersion.evaluator_id, EvaluatorVersion.config)
            .join(Evaluator, Evaluator.id == EvaluatorVersion.evaluator_id)
            .where(
                EvaluatorVersion.id.in_(body.evaluator_version_ids),
                Evaluator.project_id == project_id,
                Evaluator.archived_at.is_(None),
            )
        )
    )
    if set(body.evaluator_version_ids) - {row.id for row in evaluators}:
        raise Unprocessable(
            "An evaluator does not exist in the project of the dataset, or it is archived.",
            code="unknown_evaluator",
        )
    if len({row.evaluator_id for row in evaluators}) != len(body.evaluator_version_ids):
        raise Unprocessable("Choose each evaluator only once.")
    measured: set[tuple[UUID | None, str]] = {(None, metric.key) for metric in RUN_METRICS}
    for row in evaluators:
        measured |= {(row.id, metric.key) for metric in metrics_of(parse_config(row.config))}
    for threshold in body.gate:
        if (threshold.evaluator_version_id, threshold.metric) not in measured:
            raise Unprocessable(
                f"The experiment does not measure {threshold.metric!r}, which a threshold needs.",
                code="unknown_metric",
            )


async def _enqueue(ctx: OrgContext, experiment: Experiment) -> None:
    try:
        await enqueue_experiment(ctx.org_id, experiment.id, experiment.stretch)
    except Exception:
        log.exception("enqueue_failed", experiment_id=str(experiment.id))
        experiment.status = ExperimentStatus.FAILED
        experiment.status_message = "The experiment could not be queued."
        await ctx.session.commit()
        error = AppError("The experiment could not be queued. Try again.", code="queue_unavailable")
        error.status_code = 503
        raise error from None


async def _check_capacity(ctx: OrgContext) -> None:
    active = await ctx.session.scalar(
        select(func.count()).where(
            Experiment.organization_id == ctx.org_id, Experiment.status.in_(ACTIVE)
        )
    )
    if (active or 0) >= MAX_ACTIVE:
        raise Conflict(
            f"An organization can have {MAX_ACTIVE} unfinished experiments at a time.",
            code="too_many_experiments",
        )


@router.post("/experiments", status_code=202)
async def start_experiment(body: ExperimentIn, ctx: WriteCtx) -> ExperimentOut:
    """Run every example with every agent version. The runs act for the caller, and tools really
    take effect."""
    await enforce_rate_limit("experiments", str(ctx.org_id), limit=20, window_seconds=60)
    row = (
        await ctx.session.execute(
            visible(ctx, Dataset)
            .join(DatasetVersion, DatasetVersion.dataset_id == Dataset.id)
            .where(DatasetVersion.id == body.dataset_version_id)
            .with_only_columns(Dataset.project_id, DatasetVersion.example_count)
        )
    ).one_or_none()
    if row is None:
        raise NotFound("Dataset version not found.")
    project_id, example_count = row
    await get_project(ctx, project_id, active=True)
    await _check_versions(ctx, project_id, body)
    if example_count == 0:
        raise Unprocessable("Add examples to the dataset first.", code="empty_dataset")
    if example_count * len(body.agent_version_ids) > MAX_RESULTS:
        raise Unprocessable(
            f"An experiment can have at most {MAX_RESULTS:,} runs. Use a smaller dataset or fewer "
            "agent versions.",
            code="too_large",
        )
    await _check_capacity(ctx)

    experiment = Experiment(
        id=uuid4(),
        organization_id=ctx.org_id,
        project_id=project_id,
        dataset_version_id=body.dataset_version_id,
        name=body.name,
        status=ExperimentStatus.QUEUED,
        concurrency=body.concurrency,
        gate=[threshold.model_dump(mode="json") for threshold in body.gate],
        stretch=0,
        created_by=ctx.user.id,
    )
    ctx.session.add(experiment)
    await ctx.session.flush()
    variants = [
        ExperimentVariant(
            id=uuid4(),
            organization_id=ctx.org_id,
            experiment_id=experiment.id,
            agent_version_id=version_id,
            position=position,
        )
        for position, version_id in enumerate(body.agent_version_ids, 1)
    ]
    ctx.session.add_all(variants)
    ctx.session.add_all(
        ExperimentEvaluator(
            organization_id=ctx.org_id,
            experiment_id=experiment.id,
            evaluator_version_id=version_id,
            position=position,
        )
        for position, version_id in enumerate(body.evaluator_version_ids, 1)
    )
    await ctx.session.flush()
    example_ids = list(
        await ctx.session.scalars(
            select(DatasetExample.id).where(
                DatasetExample.dataset_version_id == body.dataset_version_id
            )
        )
    )
    ctx.session.add_all(
        ExperimentResult(
            organization_id=ctx.org_id,
            experiment_id=experiment.id,
            variant_id=variant.id,
            example_id=example_id,
            status=ResultStatus.PENDING,
        )
        for variant in variants
        for example_id in example_ids
    )
    audit(
        ctx,
        "experiment.started",
        experiment.id,
        name=body.name,
        runs=len(variants) * len(example_ids),
    )
    await ctx.session.commit()
    await _enqueue(ctx, experiment)
    await ctx.session.refresh(experiment)
    return await _detail(ctx, experiment)


async def _side(
    ctx: OrgContext, variant_id: UUID
) -> tuple[Experiment, ComparisonSideOut, list[Column], dict[UUID, dict[str, float]], set[str]]:
    experiment = await ctx.session.scalar(
        visible(ctx, Experiment)
        .join(ExperimentVariant, ExperimentVariant.experiment_id == Experiment.id)
        .where(ExperimentVariant.id == variant_id)
    )
    if experiment is None:
        raise NotFound("Experiment not found.")
    if experiment.status in ACTIVE:
        raise Conflict("Wait until the experiment has finished.", code="not_finished")
    variant = (await _variants(ctx, ExperimentVariant.id == variant_id))[variant_id]
    columns = await load_columns(ctx.session, experiment.id)
    found = await averages(ctx.session, experiment.id, columns)
    mock = {a.column.key for a in found if a.variant_id == variant_id and a.is_mock}
    values = await load_values(ctx.session, variant_id)
    unanswered = sum(Column(LATENCY).key not in value for value in values.values())
    side = ComparisonSideOut(
        **variant.model_dump(),
        experiment_id=experiment.id,
        experiment_name=experiment.name,
        unanswered=unanswered,
    )
    return experiment, side, columns, values, mock


@router.get("/experiments/compare")
async def compare_experiments(baseline: UUID, candidate: UUID, ctx: ReadCtx) -> ComparisonOut:
    """Compare two agent versions, given by the ids of their variants. They can belong to the same
    experiment or to two experiments on the same version of a dataset."""
    if baseline == candidate:
        raise Unprocessable("Choose two different agent versions or experiments.")
    before, before_side, before_columns, before_values, before_mock = await _side(ctx, baseline)
    after, after_side, after_columns, after_values, after_mock = await _side(ctx, candidate)
    if before.dataset_version_id != after.dataset_version_id:
        raise Unprocessable(
            "These experiments used different versions of a dataset, so their results cannot be "
            "compared.",
            code="different_dataset",
        )
    after_keys = {column.key for column in after_columns}
    shared = [column for column in before_columns if column.key in after_keys]
    shared_keys = {column.key for column in shared}
    compared = await asyncio.to_thread(
        compare_columns, shared, before_values, after_values, before_mock | after_mock
    )
    dataset = (
        await ctx.session.execute(
            select(Dataset.id, Dataset.name, DatasetVersion.number)
            .join(DatasetVersion, DatasetVersion.dataset_id == Dataset.id)
            .where(DatasetVersion.id == before.dataset_version_id)
        )
    ).one()
    examples = list(
        await ctx.session.execute(
            select(
                DatasetExample.id,
                DatasetExample.position,
                func.left(DatasetExample.input, _PREVIEW).label("preview"),
            )
            .where(DatasetExample.dataset_version_id == before.dataset_version_id)
            .order_by(DatasetExample.position)
        )
    )
    return ComparisonOut(
        dataset_id=dataset.id,
        dataset_name=dataset.name,
        dataset_version=dataset.number,
        total=len(examples),
        baseline=before_side,
        candidate=after_side,
        metrics=[
            ComparedMetricOut(
                **metric_out(column).model_dump(),
                pairs=found.pairs,
                baseline_mean=found.baseline_mean,
                candidate_mean=found.candidate_mean,
                difference=found.difference,
                interval=found.interval,
                improved=found.improved,
                regressed=found.regressed,
                unchanged=found.unchanged,
                verdict=found.verdict,
                is_mock=column.key in before_mock | after_mock,
            )
            for column, found in compared
        ],
        not_compared=sorted(
            {
                column.evaluator_name
                for column in (*before_columns, *after_columns)
                if column.key not in shared_keys and column.evaluator_name
            }
        ),
        examples=[
            ComparedExampleOut(
                example_id=example.id,
                position=example.position,
                input_preview=example.preview,
                baseline=before_values.get(example.id, {}),
                candidate=after_values.get(example.id, {}),
            )
            for example in examples
        ],
    )


@router.get("/experiments/{experiment_id}")
async def read_experiment(experiment_id: UUID, ctx: ReadCtx) -> ExperimentOut:
    return await _detail(ctx, await get_experiment(ctx, experiment_id))


@router.post("/experiments/{experiment_id}/cancel", status_code=202)
async def cancel_experiment(experiment_id: UUID, ctx: WriteCtx) -> ExperimentOut:
    """Stop the runs in progress and start no others. What has finished is kept."""
    experiment = await get_experiment(ctx, experiment_id)
    if experiment.status not in ACTIVE:
        raise Conflict("This experiment has already finished.", code="already_finished")
    await events.request_cancel(experiment_id)
    stopped = await stop_idle(ctx.session, experiment_id)
    audit(ctx, "experiment.cancelled", experiment_id)
    await ctx.session.commit()
    if stopped:
        await publish_end(experiment_id, ExperimentStatus.CANCELLED)
    await ctx.session.refresh(experiment)
    return await _detail(ctx, experiment)


@router.post("/experiments/{experiment_id}/resume", status_code=202)
async def resume_experiment(
    experiment_id: UUID, body: ExperimentResumeIn, ctx: WriteCtx
) -> ExperimentOut:
    """Go on with an experiment that was cancelled, paused or interrupted, or repeat what failed."""
    experiment = await get_experiment(ctx, experiment_id, lock=True)
    if experiment.created_by != ctx.user.id:
        raise Forbidden(
            "Only the person who started an experiment can resume it, because its runs act for "
            "that person."
        )
    if experiment.status in ACTIVE and not stalled(experiment):
        raise Conflict("This experiment is still running.", code="still_running")
    if experiment.status not in ACTIVE:
        await _check_capacity(ctx)
    if not await reopen_results(ctx.session, experiment_id, retry_failed=body.retry_failed):
        raise Conflict("There is nothing left to run.", code="nothing_to_do")
    experiment.status = ExperimentStatus.QUEUED
    experiment.stretch += 1
    experiment.claim = experiment.lease_expires_at = None
    experiment.passed = experiment.finished_at = experiment.status_message = None
    audit(ctx, "experiment.resumed", experiment_id, retry_failed=body.retry_failed)
    # Before the commit, so that the next worker cannot see the old request to cancel.
    await events.reset(experiment_id)
    await ctx.session.commit()
    await _enqueue(ctx, experiment)
    await ctx.session.refresh(experiment)
    return await _detail(ctx, experiment)


@router.get("/experiments/{experiment_id}/events")
async def stream_experiment(
    experiment_id: UUID, ctx: ReadCtx, last_event_id: LastEventId = "0"
) -> EventSourceResponse:
    """Progress as Server-Sent Events. They carry ids and states, never what a run produced."""
    await get_experiment(ctx, experiment_id)
    org_id = ctx.org_id
    # A stream can stay open for minutes, so give the connection back before it starts.
    await ctx.session.close()

    async def closing_event() -> ServerSentEvent | None:
        async with session_scope(org_id=org_id) as session:
            status = await session.scalar(
                select(Experiment.status).where(Experiment.id == experiment_id)
            )
        if status is None or status in ACTIVE:
            return None
        return ServerSentEvent("{}", event=CLOSING_EVENTS[status])

    async def stream() -> AsyncIterator[ServerSentEvent]:
        finished = await closing_event()
        if finished is not None:
            yield finished
            return
        async for event in events.follow(experiment_id, last_event_id):
            if event is not None:
                yield ServerSentEvent(json.dumps(event.data), event=event.type, id=event.id)
            elif final := await closing_event():
                yield final
                return

    return EventSourceResponse(
        stream(),
        headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
        ping=15,
    )


def _example_out(row: DatasetExample) -> ExampleOut:
    return ExampleOut(id=row.id, position=row.position, **to_example(row).model_dump())


ResultRow = Row[ExperimentResult, AgentRun | None, bool, int, float | None]


def _results_query(ctx: OrgContext) -> Select[ExperimentResult, AgentRun | None, bool, int, Any]:
    rated = HumanRating.result_id == ExperimentResult.id
    return select(
        ExperimentResult,
        AgentRun,
        # NULL without a run, and then there is nothing to hide.
        func.coalesce(output_hidden(ctx.org_id, ctx.user.id), False),
        select(func.count()).where(rated).scalar_subquery(),
        select(func.avg(HumanRating.rating)).where(rated).scalar_subquery(),
    ).outerjoin(AgentRun, AgentRun.id == ExperimentResult.run_id)


def _run_facts(run: AgentRun | None, *, hidden: bool) -> dict[str, Any]:
    """What a result shows of its run. Time, tokens and cost are known once the run has ended."""
    if run is None:
        return {"is_mock": False, "output_preview": None}
    facts: dict[str, Any] = {
        "is_mock": run.is_mock,
        "output_preview": None if hidden or run.output is None else run.output[:_PREVIEW],
    }
    if run.started_at and run.finished_at:
        facts["latency_ms"] = round((run.finished_at - run.started_at).total_seconds() * 1000)
        facts["tokens"] = run.input_tokens + run.output_tokens
        facts["cost_usd"] = run.cost_usd
    return facts


async def _results(
    ctx: OrgContext, condition: ColumnElement[bool]
) -> list[tuple[ResultOut, ResultRow]]:
    rows = list(await ctx.session.execute(_results_query(ctx).where(condition)))
    hidden = {row[0].id for row in rows if row[2]}
    scores: dict[UUID, list[ScoreOut]] = {row[0].id: [] for row in rows}
    for score in await ctx.session.scalars(
        select(EvaluationScore).where(EvaluationScore.result_id.in_(scores))
    ):
        scores[score.result_id].append(
            ScoreOut(
                metric=f"{score.evaluator_version_id}:{score.metric}",
                status=score.status,
                value=score.value,
                explanation=None if score.result_id in hidden else score.explanation,
                error_code=score.error_code,
                is_mock=score.is_mock,
                provider_kind=score.provider_kind,
                model=score.model,
                prompt_version=score.prompt_version,
            )
        )
    found = []
    for row in rows:
        result, run, is_hidden, ratings, average = row
        found.append(
            (
                ResultOut(
                    id=result.id,
                    variant_id=result.variant_id,
                    run_id=result.run_id,
                    trace_id=run.trace_id if run else None,
                    status=result.status,
                    error_code=result.error_code,
                    error_message=visible_error(result.error_message, hidden=is_hidden),
                    output_hidden=is_hidden,
                    **_run_facts(run, hidden=is_hidden),
                    scores=scores[result.id],
                    ratings=ratings,
                    average_rating=average,
                ),
                row,
            )
        )
    return found


@router.get("/experiments/{experiment_id}/results")
async def list_results(
    experiment_id: UUID, ctx: ReadCtx, page: PageDep, show: ResultFilter | None = None
) -> Page[ExampleResultsOut]:
    """The result matrix: one row per example, with the result of every agent version."""
    experiment = await get_experiment(ctx, experiment_id)
    of_experiment = ExperimentResult.experiment_id == experiment_id
    query = select(DatasetExample).where(
        DatasetExample.dataset_version_id == experiment.dataset_version_id
    )
    if show is not None:
        if show is ResultFilter.UNSCORED:
            condition: ColumnElement[bool] = (
                select(EvaluationScore.id)
                .where(
                    EvaluationScore.result_id == ExperimentResult.id,
                    EvaluationScore.status == ScoreStatus.FAILED,
                )
                .exists()
            )
        else:
            condition = ExperimentResult.status == ResultStatus(show)
        query = query.where(
            DatasetExample.id.in_(
                select(ExperimentResult.example_id).where(of_experiment, condition)
            )
        )
    total = await ctx.session.scalar(select(func.count()).select_from(query.subquery()))
    examples = list(
        await ctx.session.scalars(
            query.order_by(DatasetExample.position).limit(page.limit).offset(page.offset)
        )
    )
    order = list(await _variants(ctx, ExperimentVariant.experiment_id == experiment_id))
    by_example: dict[UUID, list[ResultOut]] = {example.id: [] for example in examples}
    for result, row in await _results(
        ctx, of_experiment & ExperimentResult.example_id.in_(by_example)
    ):
        by_example[row[0].example_id].append(result)
    return Page(
        items=[
            ExampleResultsOut(
                example=_example_out(example),
                results=sorted(by_example[example.id], key=lambda r: order.index(r.variant_id)),
            )
            for example in examples
        ],
        total=total or 0,
        limit=page.limit,
        offset=page.offset,
    )


async def _visible_result(ctx: OrgContext, result_id: UUID) -> tuple[ResultOut, ResultRow]:
    experiments = visible(ctx, Experiment).with_only_columns(Experiment.id)
    found = await _results(
        ctx, (ExperimentResult.id == result_id) & ExperimentResult.experiment_id.in_(experiments)
    )
    if not found:
        raise NotFound("Result not found.")
    return found[0]


@router.get("/experiment-results/{result_id}")
async def read_result(result_id: UUID, ctx: ReadCtx) -> ResultDetailOut:
    result, row = await _visible_result(ctx, result_id)
    run = row[1]
    variant = (await _variants(ctx, ExperimentVariant.id == result.variant_id))[result.variant_id]
    ratings = await ctx.session.execute(
        select(HumanRating, User.name)
        .outerjoin(User, User.id == HumanRating.user_id)
        .where(HumanRating.result_id == result_id)
        .order_by(HumanRating.created_at)
    )
    return ResultDetailOut(
        **result.model_dump(),
        experiment_id=row[0].experiment_id,
        example=_example_out(await ctx.session.get_one(DatasetExample, row[0].example_id)),
        agent_name=variant.agent_name,
        version=variant.version,
        output=None if result.output_hidden or run is None else run.output,
        human_ratings=[
            RatingOut(
                id=rating.id,
                rater_name=name,
                own=rating.user_id == ctx.user.id,
                rating=rating.rating,
                # A comment can quote the answer.
                comment="" if result.output_hidden else rating.comment,
                updated_at=rating.updated_at,
            )
            for rating, name in ratings
        ],
        evaluation_cost_usd=await evaluation_cost(
            ctx.session, select(ExperimentResult.id).where(ExperimentResult.id == result_id)
        ),
    )


@router.put("/experiment-results/{result_id}/rating", status_code=204)
async def rate_result(result_id: UUID, body: RatingIn, ctx: WriteCtx) -> None:
    """Rate an answer, or change the caller's earlier rating of it."""
    result, _ = await _visible_result(ctx, result_id)
    if result.output_hidden:
        raise Forbidden("This answer is hidden from you, so you cannot rate it.")
    if result.status is not ResultStatus.SUCCEEDED:
        raise Conflict("There is no answer to rate.", code="no_answer")
    changes = {"rating": body.rating, "comment": body.comment}
    await ctx.session.execute(
        insert(HumanRating)
        .values(
            id=uuid4(),
            organization_id=ctx.org_id,
            result_id=result_id,
            user_id=ctx.user.id,
            **changes,
        )
        .on_conflict_do_update(
            index_elements=[HumanRating.result_id, HumanRating.user_id],
            set_=changes | {"updated_at": func.now()},
        )
    )
    await ctx.session.commit()


@router.get("/reviews")
async def review_queue(
    ctx: WriteCtx,
    page: PageDep,
    experiment_id: UUID | None = None,
    project_id: UUID | None = None,
) -> Page[ReviewItemOut]:
    """Answers that the caller may see and has not rated yet."""
    experiments = visible(ctx, Experiment)
    if experiment_id:
        experiments = experiments.where(Experiment.id == experiment_id)
    if project_id:
        experiments = experiments.where(Experiment.project_id == project_id)
    query = (
        select(
            ExperimentResult.id,
            Experiment.id.label("experiment_id"),
            Experiment.name.label("experiment_name"),
            Agent.name.label("agent_name"),
            AgentVersion.number,
            AgentRun,
            DatasetExample.expected_output,
        )
        .join(Experiment, Experiment.id == ExperimentResult.experiment_id)
        .join(AgentRun, AgentRun.id == ExperimentResult.run_id)
        .join(Agent, Agent.id == AgentRun.agent_id)
        .join(AgentVersion, AgentVersion.id == AgentRun.agent_version_id)
        .join(DatasetExample, DatasetExample.id == ExperimentResult.example_id)
        .where(
            ExperimentResult.experiment_id.in_(experiments.with_only_columns(Experiment.id)),
            ExperimentResult.status == ResultStatus.SUCCEEDED,
            ~output_hidden(ctx.org_id, ctx.user.id),
            ~select(HumanRating.id)
            .where(HumanRating.result_id == ExperimentResult.id, HumanRating.user_id == ctx.user.id)
            .exists(),
        )
    )
    total = await ctx.session.scalar(
        select(func.count()).select_from(query.with_only_columns(ExperimentResult.id).subquery())
    )
    rows = await ctx.session.execute(
        query.order_by(Experiment.created_at.desc(), DatasetExample.position, ExperimentResult.id)
        .limit(page.limit)
        .offset(page.offset)
    )
    return Page(
        items=[
            ReviewItemOut(
                result_id=row.id,
                experiment_id=row.experiment_id,
                experiment_name=row.experiment_name,
                agent_name=row.agent_name,
                version=row.number,
                is_mock=row.AgentRun.is_mock,
                run_id=row.AgentRun.id,
                input=row.AgentRun.input,
                expected_output=row.expected_output,
                output=row.AgentRun.output or "",
            )
            for row in rows
        ],
        total=total or 0,
        limit=page.limit,
        offset=page.offset,
    )


def _plain(cost: Decimal | None) -> str | None:
    return None if cost is None else format(cost, "f")


@router.get("/experiments/{experiment_id}/export", response_class=Response)
async def export_results(experiment_id: UUID, format: FileFormat, ctx: ReadCtx) -> Response:
    """Download every result. Answers that the caller may not read are left out and marked."""
    await get_experiment(ctx, experiment_id)
    variants = await _variants(ctx, ExperimentVariant.experiment_id == experiment_id)
    columns = [c for c in await load_columns(ctx.session, experiment_id) if c.evaluator_version_id]
    titles = {column.key: f"{column.evaluator_name}: {column.metric.label}" for column in columns}
    examples = {
        example.id: example
        for example in await ctx.session.scalars(
            select(DatasetExample).where(
                DatasetExample.id.in_(
                    select(ExperimentResult.example_id).where(
                        ExperimentResult.experiment_id == experiment_id
                    )
                )
            )
        )
    }
    rows = []
    for result, (stored, run, *_) in await _results(
        ctx, ExperimentResult.experiment_id == experiment_id
    ):
        example, variant = examples[stored.example_id], variants[result.variant_id]
        row: dict[str, Any] = {
            "example": example.position,
            "input": example.input,
            "expected_output": example.expected_output,
            "tags": example.tags,
            "agent": variant.agent_name,
            "agent_version": variant.version,
            "status": result.status,
            "error": result.error_message,
            "output": None if result.output_hidden or run is None else run.output,
            "output_hidden": result.output_hidden,
            "mock": result.is_mock or any(score.is_mock for score in result.scores),
            "latency_ms": result.latency_ms,
            "tokens": result.tokens,
            "cost_usd": _plain(result.cost_usd),
            "average_human_rating": result.average_rating,
            "run_id": str(result.run_id) if result.run_id else None,
        }
        scores = {score.metric: score for score in result.scores}
        for key, title in titles.items():
            score = scores.get(key)
            row[title] = score.value if score else None
            row[f"{title} (state)"] = score.status if score else None
        rows.append(row)
    rows.sort(key=lambda row: (row["example"], row["agent"], row["agent_version"]))
    return Response(
        write_file(format, list(rows[0]), rows),
        media_type=MEDIA_TYPES[format],
        headers={"Content-Disposition": f'attachment; filename="experiment-results.{format}"'},
    )
