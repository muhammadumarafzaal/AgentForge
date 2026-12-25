from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field

from agentforge.api.schemas import Input, Name, Output
from agentforge.evaluation.evaluators import EvaluatorConfig, Unit
from agentforge.evaluation.examples import MAX_EXAMPLES, Example, LongText, Tag
from agentforge.evaluation.statistics import Verdict
from agentforge.evaluation.summary import Threshold
from agentforge.gateway.types import ProviderKind
from agentforge.models import ExperimentStatus, ResultStatus, ScoreStatus

Description = Annotated[str, Field(max_length=2000)]


class DatasetIn(Input):
    project_id: UUID
    name: Name
    description: Description = ""


class ResourcePatch(Input):
    name: Name | None = None
    description: Description | None = None
    archived: bool | None = None


class DatasetVersionOut(Output):
    id: UUID
    dataset_id: UUID
    number: int
    note: str
    example_count: int
    created_at: datetime


class DatasetOut(BaseModel):
    id: UUID
    project_id: UUID
    name: str
    description: str
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None
    latest_version: DatasetVersionOut


class ExampleOut(Example):
    id: UUID
    position: int


class DatasetVersionDetailOut(DatasetVersionOut):
    examples: list[ExampleOut]


class DatasetVersionIn(Input):
    # The version that was edited. Saving fails when someone else has added a newer one.
    base_version: int = Field(ge=1)
    examples: list[Example] = Field(max_length=MAX_EXAMPLES)
    note: str = Field(default="", max_length=500)


class RunExampleIn(Input):
    run_id: UUID
    # Take the agent's answer as the expected one. Only sensible once a person has checked it.
    include_output: bool = True
    include_tools: bool = False
    # Used instead of the agent's answer.
    expected_output: LongText | None = None
    tags: list[Tag] = Field(default=[], max_length=20)


class RunExampleOut(BaseModel):
    version: DatasetVersionOut
    # True when the answer and the tool calls were left out, because the run used documents or
    # personal memory that not everyone with access to the dataset may read.
    left_out_private: bool


class RowErrorOut(Output):
    # The row of a spreadsheet, the line of a JSONL file, or the position in a JSON list.
    row: int
    field: str | None
    message: str


class ImportPreviewOut(BaseModel):
    examples: list[Example]
    # At most the first 100 problems.
    errors: list[RowErrorOut]
    invalid_rows: int


class MetricOut(BaseModel):
    # Unique within an experiment.
    key: str
    metric: str
    label: str
    unit: Unit
    higher_is_better: bool
    # None for a metric that every run reports.
    evaluator_version_id: UUID | None = None
    evaluator_name: str | None = None


class EvaluatorIn(Input):
    project_id: UUID
    name: Name
    description: Description = ""
    config: EvaluatorConfig


class EvaluatorVersionIn(Input):
    config: EvaluatorConfig


class EvaluatorVersionOut(BaseModel):
    id: UUID
    evaluator_id: UUID
    number: int
    config: EvaluatorConfig
    metrics: list[MetricOut]
    created_at: datetime


class EvaluatorOut(BaseModel):
    id: UUID
    project_id: UUID
    name: str
    description: str
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None
    latest_version: EvaluatorVersionOut


class ExperimentIn(Input):
    name: Name
    dataset_version_id: UUID
    agent_version_ids: list[UUID] = Field(min_length=1, max_length=5)
    evaluator_version_ids: list[UUID] = Field(default=[], max_length=10)
    # Examples that run at the same time.
    concurrency: int = Field(default=3, ge=1, le=5)
    gate: list[Threshold] = Field(default=[], max_length=20)


class ExperimentResumeIn(Input):
    # Also repeat examples and evaluators that failed. Without it only open ones are run.
    retry_failed: bool = False


class VariantOut(BaseModel):
    id: UUID
    agent_id: UUID
    agent_name: str
    agent_version_id: UUID
    version: int


class ExperimentSummaryOut(BaseModel):
    id: UUID
    project_id: UUID
    dataset_id: UUID
    dataset_name: str
    dataset_version_id: UUID
    dataset_version: int
    name: str
    status: ExperimentStatus
    # The worker disappeared. The person who started the experiment can resume it.
    stalled: bool
    # Whether every threshold is kept. None without thresholds, and until the end.
    passed: bool | None
    is_mock: bool
    variants: list[VariantOut]
    total: int
    # The number of results in each state.
    results: dict[ResultStatus, int]
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class AverageOut(BaseModel):
    metric: str = Field(description="The key of the metric.")
    variant_id: UUID
    # None when no example has a value.
    mean: float | None
    scored: int
    # Examples that do not say what the evaluator needs.
    not_applicable: int
    # Examples without a value, because the agent or the evaluator failed or has not finished.
    missing: int
    total: int
    is_mock: bool


class ThresholdOut(BaseModel):
    threshold: Threshold
    metric: str
    variant_id: UUID
    met: bool


class AgreementOut(BaseModel):
    """How the ratings of a judge relate to those people gave for the same answers."""

    evaluator_version_id: UUID
    evaluator_name: str
    ratings: int
    # Shares of the ratings.
    exact: float
    within_one: float
    # Positive when the judge is more generous than people.
    bias: float
    is_mock: bool


class ExperimentOut(ExperimentSummaryOut):
    # Why it failed, was paused, or waits for other runs to finish.
    status_message: str | None
    concurrency: int
    # True for the person who started it. Its runs act for that person, so nobody else can resume.
    own: bool
    metrics: list[MetricOut]
    averages: list[AverageOut]
    gate: list[ThresholdOut]
    agreement: list[AgreementOut]
    # None when any part of the cost is unknown.
    runs_cost_usd: Decimal | None
    evaluation_cost_usd: Decimal | None


class ScoreOut(BaseModel):
    metric: str = Field(description="The key of the metric.")
    status: ScoreStatus
    value: float | None
    # None when the caller may not see what the run produced.
    explanation: str | None
    error_code: str | None
    is_mock: bool
    # The judge or embedding model.
    provider_kind: ProviderKind | None
    model: str | None
    prompt_version: int | None


class ResultOut(BaseModel):
    id: UUID
    variant_id: UUID
    run_id: UUID | None
    trace_id: str | None
    status: ResultStatus
    error_code: str | None
    error_message: str | None
    is_mock: bool
    # True when the run used documents or personal memory that the caller may not read.
    output_hidden: bool
    # The beginning of the answer.
    output_preview: str | None
    latency_ms: int | None = None
    tokens: int | None = None
    cost_usd: Decimal | None = None
    scores: list[ScoreOut]
    ratings: int
    average_rating: float | None


class ExampleResultsOut(BaseModel):
    """One row of the result matrix."""

    example: ExampleOut
    results: list[ResultOut]


class ResultFilter(StrEnum):
    FAILED = "failed"
    NEEDS_APPROVAL = "needs_approval"
    # An evaluator failed.
    UNSCORED = "unscored"


class RatingIn(Input):
    rating: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=2000)


class RatingOut(BaseModel):
    id: UUID
    rater_name: str | None
    own: bool
    rating: int
    comment: str
    updated_at: datetime


class ResultDetailOut(ResultOut):
    experiment_id: UUID
    example: ExampleOut
    agent_name: str
    version: int
    output: str | None
    human_ratings: list[RatingOut]
    # What judges and embeddings cost for this answer. None when unknown.
    evaluation_cost_usd: Decimal | None


class ReviewItemOut(BaseModel):
    """An answer to rate. Ratings of a judge are left out, so that they influence nobody."""

    result_id: UUID
    experiment_id: UUID
    experiment_name: str
    agent_name: str
    version: int
    is_mock: bool
    run_id: UUID
    input: str
    expected_output: str | None
    output: str


class ComparedMetricOut(MetricOut):
    # Examples that have a value on both sides. Everything below covers only these.
    pairs: int
    baseline_mean: float | None
    candidate_mean: float | None
    difference: float | None
    # The 95 % confidence interval of the mean difference. None with too few examples.
    interval: tuple[float, float] | None
    improved: int
    regressed: int
    unchanged: int
    verdict: Verdict
    is_mock: bool


class ComparisonSideOut(VariantOut):
    experiment_id: UUID
    experiment_name: str
    # Examples whose run failed or never took place.
    unanswered: int


class ComparedExampleOut(BaseModel):
    example_id: UUID
    position: int
    input_preview: str
    # By the key of the metric.
    baseline: dict[str, float]
    candidate: dict[str, float]


class ComparisonOut(BaseModel):
    dataset_id: UUID
    dataset_name: str
    dataset_version: int
    total: int
    baseline: ComparisonSideOut
    candidate: ComparisonSideOut
    metrics: list[ComparedMetricOut]
    # Evaluators, by name, that only one side used, or in another version.
    not_compared: list[str]
    examples: list[ComparedExampleOut]
