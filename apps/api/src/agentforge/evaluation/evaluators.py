"""What an evaluator can measure. Its configuration is stored as an immutable version."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    model_validator,
)

from agentforge.execution.config import ModelRef
from agentforge.execution.output_schema import check_output_schema
from agentforge.gateway.embeddings import MAX_DIMENSIONS


class Unit(StrEnum):
    # A share or a yes-or-no answer, from 0 to 1.
    SCORE = "score"
    # A judgement from 1 to 5.
    RATING = "rating"
    # Cosine similarity, from -1 to 1.
    SIMILARITY = "similarity"
    MILLISECONDS = "ms"
    TOKENS = "tokens"
    US_DOLLARS = "usd"


@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    unit: Unit = Unit.SCORE
    higher_is_better: bool = True


# Known for every result without an evaluator.
COMPLETED = Metric("completed", "Completed")
LATENCY = Metric("latency", "Latency", Unit.MILLISECONDS, higher_is_better=False)
TOKENS = Metric("tokens", "Tokens", Unit.TOKENS, higher_is_better=False)
COST = Metric("cost", "Cost", Unit.US_DOLLARS, higher_is_better=False)
RUN_METRICS = (COMPLETED, LATENCY, TOKENS, COST)


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ExactMatch(_Config):
    type: Literal["exact_match"] = "exact_match"
    ignore_case: bool = False
    # Trims the ends and treats any run of white space as one space.
    ignore_whitespace: bool = True
    ignore_punctuation: bool = False


class Contains(_Config):
    type: Literal["contains"] = "contains"
    # Empty looks for the expected answer of each example.
    values: list[Annotated[str, StringConstraints(min_length=1, max_length=1000)]] = Field(
        default=[], max_length=20
    )
    match: Literal["all", "any"] = "all"
    ignore_case: bool = True


class JsonSchema(_Config):
    type: Literal["json_schema"] = "json_schema"
    output_schema: Annotated[dict[str, Any], AfterValidator(check_output_schema)]


class ToolSelection(_Config):
    type: Literal["tool_selection"] = "tool_selection"


class ToolArguments(_Config):
    type: Literal["tool_arguments"] = "tool_arguments"
    # Accepts a call that has the expected arguments and further ones.
    allow_extra: bool = False


class Trajectory(_Config):
    type: Literal["trajectory"] = "trajectory"
    # strict: the same tools in the same order. unordered: the same tools in any order.
    # subset: no tool that was not expected, but some may be missing.
    mode: Literal["strict", "unordered", "subset"] = "strict"


class Retrieval(_Config):
    type: Literal["retrieval"] = "retrieval"
    k: int = Field(default=5, ge=1, le=50)


class SemanticSimilarity(_Config):
    type: Literal["semantic_similarity"] = "semantic_similarity"
    model: ModelRef
    dimensions: int = Field(ge=8, le=MAX_DIMENSIONS)


class Judge(_Config):
    type: Literal["judge"] = "judge"
    criterion: Literal["answer_relevance", "faithfulness", "custom"]
    rubric: Annotated[str, StringConstraints(strip_whitespace=True, max_length=10_000)] = ""
    model: ModelRef
    max_output_tokens: int = Field(default=2048, ge=256, le=32_000)

    @model_validator(mode="after")
    def _rubric_belongs_to_custom(self) -> "Judge":
        if self.criterion == "custom" and not self.rubric:
            raise ValueError("Describe in the rubric what the judge should look for")
        if self.criterion != "custom" and self.rubric:
            raise ValueError("Only a custom judge has a rubric")
        return self


EvaluatorConfig = Annotated[
    ExactMatch
    | Contains
    | JsonSchema
    | ToolSelection
    | ToolArguments
    | Trajectory
    | Retrieval
    | SemanticSimilarity
    | Judge,
    Field(discriminator="type"),
]
_CONFIG: TypeAdapter[EvaluatorConfig] = TypeAdapter(EvaluatorConfig)


def parse_config(stored: dict[str, Any]) -> EvaluatorConfig:
    return _CONFIG.validate_python(stored)


def metrics_of(config: EvaluatorConfig) -> tuple[Metric, ...]:
    """Every metric the evaluator reports for each example."""
    match config:
        case ExactMatch():
            return (Metric("exact_match", "Exact match"),)
        case Contains():
            return (Metric("contains", "Contains"),)
        case JsonSchema():
            return (Metric("json_schema", "Valid JSON"),)
        case ToolSelection():
            return (
                Metric("tool_precision", "Tool precision"),
                Metric("tool_recall", "Tool recall"),
            )
        case ToolArguments():
            return (Metric("tool_arguments", "Correct arguments"),)
        case Trajectory():
            return (Metric("trajectory", f"Trajectory ({config.mode})"),)
        case Retrieval(k=k):
            return (
                Metric("hit_rate", f"Hit rate at {k}"),
                Metric("mrr", f"MRR at {k}"),
                Metric("recall", f"Recall at {k}"),
            )
        case SemanticSimilarity():
            return (Metric("similarity", "Similarity", Unit.SIMILARITY),)
        case Judge():
            return (Metric("rating", "Judge rating", Unit.RATING),)
