"""Experiments, their results and comparisons. The verdicts come from the platform's statistics."""

from typing import Annotated, Any
from uuid import UUID

from pydantic import Field

from agentforge.api.deps import OrgContext, PageParams
from agentforge.api.evaluation_schemas import ResultFilter
from agentforge.api.routes import experiments
from agentforge.api.schemas import Input
from agentforge.assistants.toolkit import Found, Turn, tool
from agentforge.assistants.tools.platform import LISTED, ProjectChoice, listed
from agentforge.core.permissions import Permission
from agentforge.evaluation.statistics import MIN_PAIRS

# Below this many examples, one example more or less can change what a result seems to say.
_FEW_EXAMPLES = 30


class ExperimentId(Input):
    experiment_id: UUID


class ResultId(Input):
    result_id: UUID


class ResultSearch(Input):
    experiment_id: UUID
    show: ResultFilter | None = None
    limit: int = Field(default=10, ge=1, le=20)
    offset: int = Field(default=0, ge=0)


class Comparison(Input):
    baseline_variant_id: Annotated[UUID, Field(description="The id of a variant, not its agent.")]
    candidate_variant_id: UUID


def _cautions(examples: int, *, is_mock: bool, unfinished: bool = False) -> list[str]:
    """What anyone who explains these numbers has to say with them."""
    cautions = []
    if is_mock:
        cautions.append(
            "Some answers or scores came from the mock provider. No model was called for them, so "
            "they say nothing about quality."
        )
    if examples < _FEW_EXAMPLES:
        cautions.append(
            f"There are only {examples} examples. Differences this small a sample shows can be "
            f"chance. With fewer than {MIN_PAIRS} pairs there is no verdict at all."
        )
    if unfinished:
        cautions.append("The experiment has not finished, so these numbers will still change.")
    return cautions


@tool(Permission.READ, ProjectChoice)
async def list_experiments(ctx: OrgContext, _: Turn, arguments: ProjectChoice) -> Found:
    """List experiments, newest first. A variant is one agent version that an experiment ran."""
    page = await experiments.list_experiments(ctx, LISTED, project_id=arguments.project_id)
    fields = ("id", "name", "status", "passed", "is_mock", "dataset_name", "dataset_version")
    return Found(listed(page, *fields, "variants", "total", "results", "created_at"))


@tool(Permission.READ, ExperimentId)
async def get_experiment(ctx: OrgContext, _: Turn, arguments: ExperimentId) -> Found:
    """Read one experiment: the average of every metric for each variant, its thresholds, and how
    far a judge agrees with people. "missing" counts examples without a value. They are not zeros."""
    found = await experiments.read_experiment(arguments.experiment_id, ctx)
    examples = found.total // max(len(found.variants), 1)
    data: dict[str, Any] = found.model_dump(mode="json")
    data["cautions"] = _cautions(
        examples, is_mock=found.is_mock, unfinished=found.finished_at is None
    )
    return Found(data)


@tool(Permission.READ, ResultSearch)
async def list_results(ctx: OrgContext, _: Turn, arguments: ResultSearch) -> Found:
    """List the examples of an experiment with the answer and scores of every variant. Use "show"
    for only the failed ones, those that needed an approval, or those an evaluator could not
    score."""
    page = await experiments.list_results(
        arguments.experiment_id,
        ctx,
        PageParams(arguments.limit, arguments.offset),
        show=arguments.show,
    )
    return Found(listed(page, "example", "results"), max_text=600)


@tool(Permission.READ, ResultId)
async def get_result(ctx: OrgContext, _: Turn, arguments: ResultId) -> Found:
    """Read one result in full: the example, the answer, the scores and their explanations."""
    result = await experiments.read_result(arguments.result_id, ctx)
    return Found(result.model_dump(mode="json"), max_text=6000)


@tool(Permission.READ, Comparison)
async def compare_variants(ctx: OrgContext, _: Turn, arguments: Comparison) -> Found:
    """Compare two variants on the examples they share. "verdict" is the platform's conclusion for
    each metric, "interval" the 95 % confidence interval of the mean difference. The verdicts
    "inconclusive", "too_few" and "mock" mean that no difference was shown."""
    found = await experiments.compare_experiments(
        arguments.baseline_variant_id, arguments.candidate_variant_id, ctx
    )
    data = found.model_dump(mode="json", exclude={"examples"})
    is_mock = any(metric.is_mock for metric in found.metrics)
    data["cautions"] = _cautions(found.total, is_mock=is_mock)
    return Found(data)
