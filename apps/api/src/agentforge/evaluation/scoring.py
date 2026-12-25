"""Applies evaluators to one finished run."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.core.db import session_scope
from agentforge.core.logging import redact
from agentforge.evaluation import metrics
from agentforge.evaluation.evaluators import (
    Contains,
    EvaluatorConfig,
    ExactMatch,
    JsonSchema,
    Judge,
    Retrieval,
    SemanticSimilarity,
    ToolArguments,
    ToolSelection,
    Trajectory,
    metrics_of,
)
from agentforge.evaluation.judge import PROMPT_VERSION, Judged, judge
from agentforge.evaluation.metrics import Call, FoundDocument, describe_calls
from agentforge.execution.output_schema import output_problem
from agentforge.gateway.embeddings import build_embedder
from agentforge.gateway.factory import build_provider
from agentforge.gateway.types import ErrorKind, ModelProvider, ProviderError, ProviderKind
from agentforge.knowledge.embedding import Embedder, EmbedderFactory, load_embedding_model
from agentforge.models import (
    AgentRun,
    CallStatus,
    DatasetExample,
    Document,
    EvaluationScore,
    RetrievalLog,
    ScoreStatus,
    ToolExecution,
)

log = structlog.get_logger()

_MODEL_TIMEOUT_SECONDS = 180
_MAX_EXPLANATION = 4000


@dataclass(frozen=True)
class Evidence:
    """What a run did, next to what its example expects."""

    org_id: UUID
    result_id: UUID
    input: str
    output: str
    is_mock: bool
    expected_output: str | None
    expected_calls: list[Call] | None
    expected_sources: list[str] | None
    calls: list[Call]
    tool_outputs: list[str]
    documents: list[FoundDocument]


@dataclass(frozen=True)
class Providers:
    """How to reach models. Tests replace these."""

    model: Callable[..., ModelProvider] = build_provider
    embedder: EmbedderFactory = build_embedder


@dataclass(frozen=True)
class Outcome:
    # One value per metric of the evaluator. None where the metric is undefined.
    values: tuple[float | None, ...]
    explanation: str | None = None
    kind: ProviderKind | None = None
    model: str | None = None
    prompt_version: int | None = None


async def load_evidence(
    session: AsyncSession, result_id: UUID, run: AgentRun, example: DatasetExample
) -> Evidence:
    executions = list(
        await session.scalars(
            select(ToolExecution)
            .where(ToolExecution.run_id == run.id)
            .order_by(ToolExecution.started_at, ToolExecution.created_at)
        )
    )
    searches = await session.scalars(
        select(RetrievalLog.results)
        .where(RetrievalLog.run_id == run.id)
        .order_by(RetrievalLog.created_at)
    )
    found = [result["document_id"] for results in searches for result in results]
    names = {
        str(document_id): name
        for document_id, name in await session.execute(
            select(Document.id, Document.name).where(Document.id.in_(set(map(UUID, found))))
        )
    }
    expected = example.expected_tools
    return Evidence(
        org_id=run.organization_id,
        result_id=result_id,
        input=run.input,
        output=run.output or "",
        is_mock=run.is_mock,
        expected_output=example.expected_output,
        # Stored arguments are redacted, so the expected ones have to be for the comparison.
        expected_calls=None
        if expected is None
        else [Call(tool["name"], redact(tool.get("arguments"))) for tool in expected],
        expected_sources=example.expected_sources,
        calls=[Call(execution.tool_name, execution.arguments) for execution in executions],
        tool_outputs=[e.output for e in executions if e.status is CallStatus.SUCCEEDED],
        documents=[FoundDocument(document_id, names.get(document_id)) for document_id in found],
    )


def _undefined(reason: str) -> Outcome:
    return Outcome((), reason)


def _yes_or_no(answer: bool, explanation: str | None = None) -> Outcome:
    return Outcome((float(answer),), None if answer else explanation)


_NO_ANSWER = "The example has no expected answer."
_NO_TOOLS = "The example does not say which tools to expect."


def _score_tools(config: ToolSelection | ToolArguments | Trajectory, evidence: Evidence) -> Outcome:
    expected, actual = evidence.expected_calls, evidence.calls
    if expected is None:
        return _undefined(_NO_TOOLS)
    if isinstance(config, ToolSelection):
        wanted, used = {c.name for c in expected}, {c.name for c in actual}
        notes = [
            f"{label}: {', '.join(sorted(names))}."
            for label, names in (("Missing", wanted - used), ("Unexpected", used - wanted))
            if names
        ]
        return Outcome(metrics.tool_selection(expected, actual), " ".join(notes) or None)
    if isinstance(config, Trajectory):
        called = describe_calls([Call(call.name) for call in actual]) or "no tool"
        return _yes_or_no(
            metrics.trajectory_matches(expected, actual, config.mode), f"The agent used: {called}."
        )
    unmatched = metrics.unmatched_calls(expected, actual, allow_extra=config.allow_extra)
    if unmatched is None:
        return _undefined("The example does not say which arguments to expect.")
    wanted_calls = sum(call.arguments is not None for call in expected)
    explanation = f"No such call: {describe_calls(unmatched)}." if unmatched else None
    return Outcome((1 - len(unmatched) / wanted_calls,), explanation)


def _score_without_model(config: EvaluatorConfig, evidence: Evidence) -> Outcome:
    output = evidence.output
    match config:
        case ExactMatch():
            if evidence.expected_output is None:
                return _undefined(_NO_ANSWER)
            return _yes_or_no(metrics.exact_match(evidence.expected_output, output, config))
        case Contains():
            values = config.values or (
                [] if evidence.expected_output is None else [evidence.expected_output]
            )
            if not values:
                return _undefined(_NO_ANSWER)
            missing = metrics.missing_values(values, output, ignore_case=config.ignore_case)
            found = not missing if config.match == "all" else len(missing) < len(values)
            return _yes_or_no(found, f"Not found: {', '.join(missing)}")
        case JsonSchema():
            problem = output_problem(config.output_schema, output)
            return _yes_or_no(problem is None, problem)
        case ToolSelection() | ToolArguments() | Trajectory():
            return _score_tools(config, evidence)
        case Retrieval():
            if not evidence.expected_sources:
                return _undefined("The example does not say which sources to expect.")
            return Outcome(
                metrics.retrieval_quality(evidence.expected_sources, evidence.documents, config.k),
                None if evidence.documents else "The agent found no documents.",
            )
        case _:
            raise TypeError(f"{config.type} needs a model")


async def _similarity(
    config: SemanticSimilarity, evidence: Evidence, factory: EmbedderFactory
) -> Outcome:
    if evidence.expected_output is None:
        return _undefined(_NO_ANSWER)
    if not evidence.output.strip():
        return _undefined("The answer is empty.")
    async with session_scope(org_id=evidence.org_id) as session:
        target = await load_embedding_model(
            session,
            evidence.org_id,
            config.model.provider_id,
            config.model.model,
            config.dimensions,
        )
    async with Embedder(
        target, experiment_result_id=evidence.result_id, factory=factory
    ) as embedder:
        # Both texts are of the same kind, so both are embedded the same way.
        expected, actual = await embedder.embed(
            [evidence.expected_output, evidence.output], "document"
        )
    return Outcome((metrics.cosine(expected, actual),), kind=target.kind, model=target.model)


async def _judge(
    config: Judge, evidence: Evidence, factory: Callable[..., ModelProvider]
) -> Outcome:
    if config.criterion == "faithfulness" and not evidence.tool_outputs:
        return _undefined("The agent used no source that its answer could be checked against.")
    judged = Judged(
        evidence.input, evidence.output, evidence.expected_output, evidence.tool_outputs
    )
    judgement = await judge(evidence.org_id, evidence.result_id, config, judged, factory)
    return Outcome(
        (float(judgement.rating),),
        judgement.rationale,
        judgement.kind,
        judgement.model,
        PROMPT_VERSION,
    )


async def _apply(config: EvaluatorConfig, evidence: Evidence, providers: Providers) -> Outcome:
    if isinstance(config, SemanticSimilarity | Judge):
        try:
            async with asyncio.timeout(_MODEL_TIMEOUT_SECONDS):
                if isinstance(config, Judge):
                    return await _judge(config, evidence, providers.model)
                return await _similarity(config, evidence, providers.embedder)
        except TimeoutError:
            raise ProviderError(ErrorKind.TIMEOUT, "The model did not answer in time.") from None
    return _score_without_model(config, evidence)


async def score(
    evaluator_version_id: UUID, config: EvaluatorConfig, evidence: Evidence, providers: Providers
) -> list[EvaluationScore]:
    """One row per metric. A failure of the evaluator is stored as such and has no value."""
    error: tuple[str, str] | None = None
    outcome = Outcome(())
    try:
        outcome = await _apply(config, evidence, providers)
    except ProviderError as exc:
        error = (exc.kind, exc.message)
    except Exception:
        log.exception("evaluator_crashed", evaluator_version_id=str(evaluator_version_id))
        error = ("internal_error", "The evaluator failed unexpectedly.")
    measured = metrics_of(config)
    values = outcome.values or (None,) * len(measured)
    explanation = error[1] if error else outcome.explanation
    if explanation is not None:
        explanation = redact(explanation).replace("\0", "")[:_MAX_EXPLANATION]
    unscored = ScoreStatus.FAILED if error else ScoreStatus.NOT_APPLICABLE
    return [
        EvaluationScore(
            organization_id=evidence.org_id,
            result_id=evidence.result_id,
            evaluator_version_id=evaluator_version_id,
            metric=metric.key,
            status=unscored if value is None else ScoreStatus.SCORED,
            value=value,
            explanation=explanation,
            error_code=error[0] if error else None,
            is_mock=evidence.is_mock or outcome.kind is ProviderKind.MOCK,
            provider_kind=outcome.kind,
            model=outcome.model,
            prompt_version=outcome.prompt_version,
        )
        for metric, value in zip(measured, values, strict=True)
    ]
