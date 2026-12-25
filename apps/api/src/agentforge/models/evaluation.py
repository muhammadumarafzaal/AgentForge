from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    ARRAY,
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentforge.gateway.types import ProviderKind
from agentforge.models.agents import _tenant_fk
from agentforge.models.base import Base, IdMixin, TenantMixin, TimestampMixin, str_enum


class ExperimentStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    # Stopped by a quota. The person who started it can resume it when the quota allows.
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ResultStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    # The agent asked for an approval. Nobody is asked during an experiment, so the run was stopped.
    NEEDS_APPROVAL = "needs_approval"
    CANCELLED = "cancelled"


class ScoreStatus(StrEnum):
    SCORED = "scored"
    # The evaluator itself failed. This is never a zero.
    FAILED = "failed"
    # The example does not say what this evaluator needs, for example an expected answer.
    NOT_APPLICABLE = "not_applicable"


class Dataset(TenantMixin, TimestampMixin, Base):
    __tablename__ = "datasets"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        _tenant_fk("project_id", "projects"),
        Index(
            "uq_datasets_active_name",
            "project_id",
            "name",
            unique=True,
            postgresql_where=text("archived_at IS NULL"),
        ),
    )

    project_id: Mapped[UUID]
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(2000), server_default="", default="")
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    archived_at: Mapped[datetime | None]


class DatasetVersion(TenantMixin, IdMixin, Base):
    """Append-only, together with its examples, so results of a version stay comparable."""

    __tablename__ = "dataset_versions"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("dataset_id", "number"),
        _tenant_fk("dataset_id", "datasets"),
    )

    dataset_id: Mapped[UUID]
    number: Mapped[int]
    note: Mapped[str] = mapped_column(String(500), server_default="", default="")
    example_count: Mapped[int]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class DatasetExample(TenantMixin, IdMixin, Base):
    """Append-only. An expectation that is NULL was not given, which differs from "none"."""

    __tablename__ = "dataset_examples"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("dataset_version_id", "position"),
        _tenant_fk("dataset_version_id", "dataset_versions"),
    )

    dataset_version_id: Mapped[UUID]
    position: Mapped[int]
    input: Mapped[str] = mapped_column(Text)
    expected_output: Mapped[str | None] = mapped_column(Text)
    # Calls in order, each with a name and optionally its arguments.
    expected_tools: Mapped[list[dict] | None] = mapped_column(JSONB(none_as_null=True))
    # Names or ids of documents.
    expected_sources: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    tags: Mapped[list[str]] = mapped_column(ARRAY(String(60)), server_default="{}", default=list)
    # "metadata" is taken by SQLAlchemy.
    attributes: Mapped[dict] = mapped_column("metadata", JSONB, server_default="{}", default=dict)


class Evaluator(TenantMixin, TimestampMixin, Base):
    __tablename__ = "evaluators"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        _tenant_fk("project_id", "projects"),
        Index(
            "uq_evaluators_active_name",
            "project_id",
            "name",
            unique=True,
            postgresql_where=text("archived_at IS NULL"),
        ),
    )

    project_id: Mapped[UUID]
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(2000), server_default="", default="")
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    archived_at: Mapped[datetime | None]


class EvaluatorVersion(TenantMixin, IdMixin, Base):
    """Append-only."""

    __tablename__ = "evaluator_versions"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("evaluator_id", "number"),
        _tenant_fk("evaluator_id", "evaluators"),
    )

    evaluator_id: Mapped[UUID]
    number: Mapped[int]
    config: Mapped[dict] = mapped_column(JSONB)
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class Experiment(TenantMixin, TimestampMixin, Base):
    __tablename__ = "experiments"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        _tenant_fk("project_id", "projects"),
        _tenant_fk("dataset_version_id", "dataset_versions"),
        Index("ix_experiments_org_created", "organization_id", "created_at"),
    )

    project_id: Mapped[UUID] = mapped_column(index=True)
    dataset_version_id: Mapped[UUID] = mapped_column(index=True)
    name: Mapped[str] = mapped_column(String(120))
    status: Mapped[ExperimentStatus] = mapped_column(str_enum(ExperimentStatus, "status"))
    # Examples that run at the same time.
    concurrency: Mapped[int]
    # Thresholds. NULL in `passed` means that there are none, or no verdict yet.
    gate: Mapped[list[dict]] = mapped_column(JSONB, server_default="[]", default=list)
    passed: Mapped[bool | None]
    # Why it failed, was paused, or waits for other runs to finish.
    status_message: Mapped[str | None] = mapped_column(String(1000))
    # The worker that executes the experiment, and until when others have to leave it alone.
    claim: Mapped[UUID | None]
    lease_expires_at: Mapped[datetime | None]
    # Counts the jobs of this experiment. A long experiment is split into many.
    stretch: Mapped[int] = mapped_column(server_default="0", default=0)
    # Every run acts for this person.
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class ExperimentVariant(TenantMixin, IdMixin, Base):
    """One agent version that an experiment runs on every example. Append-only."""

    __tablename__ = "experiment_variants"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("experiment_id", "agent_version_id"),
        _tenant_fk("experiment_id", "experiments"),
        _tenant_fk("agent_version_id", "agent_versions"),
    )

    experiment_id: Mapped[UUID]
    agent_version_id: Mapped[UUID] = mapped_column(index=True)
    position: Mapped[int]


class ExperimentEvaluator(TenantMixin, IdMixin, Base):
    """Append-only."""

    __tablename__ = "experiment_evaluators"
    __table_args__ = (
        UniqueConstraint("experiment_id", "evaluator_version_id"),
        _tenant_fk("experiment_id", "experiments"),
        _tenant_fk("evaluator_version_id", "evaluator_versions"),
    )

    experiment_id: Mapped[UUID]
    evaluator_version_id: Mapped[UUID] = mapped_column(index=True)
    position: Mapped[int]


class ExperimentResult(TenantMixin, IdMixin, Base):
    """One example answered by one agent version."""

    __tablename__ = "experiment_results"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("variant_id", "example_id"),
        _tenant_fk("experiment_id", "experiments"),
        _tenant_fk("variant_id", "experiment_variants"),
        _tenant_fk("example_id", "dataset_examples"),
        _tenant_fk("run_id", "agent_runs"),
        Index("ix_experiment_results_experiment_status", "experiment_id", "status"),
    )

    experiment_id: Mapped[UUID]
    variant_id: Mapped[UUID]
    example_id: Mapped[UUID] = mapped_column(index=True)
    status: Mapped[ResultStatus] = mapped_column(
        str_enum(ResultStatus, "status"), default=ResultStatus.PENDING
    )
    # The latest run. Earlier ones of a repeated example keep their reference to the experiment.
    run_id: Mapped[UUID | None] = mapped_column(index=True)
    error_code: Mapped[str | None] = mapped_column(String(60))
    error_message: Mapped[str | None] = mapped_column(String(1000))
    finished_at: Mapped[datetime | None]


class EvaluationScore(TenantMixin, IdMixin, Base):
    __tablename__ = "evaluation_scores"
    __table_args__ = (
        UniqueConstraint("result_id", "evaluator_version_id", "metric"),
        _tenant_fk("result_id", "experiment_results"),
        _tenant_fk("evaluator_version_id", "evaluator_versions"),
        CheckConstraint("(status = 'scored') = (value IS NOT NULL)", name="value"),
    )

    result_id: Mapped[UUID]
    evaluator_version_id: Mapped[UUID] = mapped_column(index=True)
    metric: Mapped[str] = mapped_column(String(40))
    status: Mapped[ScoreStatus] = mapped_column(str_enum(ScoreStatus, "status"))
    value: Mapped[float | None]
    # The judge's reasons, or what a comparison found. Can quote the agent's answer.
    explanation: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(String(60))
    # True when the answer or the judgement came from the mock provider.
    is_mock: Mapped[bool]
    # The judge or embedding model, if one was used.
    provider_kind: Mapped[ProviderKind | None] = mapped_column(
        str_enum(ProviderKind, "provider_kind")
    )
    model: Mapped[str | None] = mapped_column(String(200))
    prompt_version: Mapped[int | None]


class HumanRating(TenantMixin, TimestampMixin, Base):
    __tablename__ = "human_ratings"
    __table_args__ = (
        UniqueConstraint("result_id", "user_id"),
        _tenant_fk("result_id", "experiment_results"),
        CheckConstraint("rating BETWEEN 1 AND 5", name="rating"),
    )

    result_id: Mapped[UUID]
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    rating: Mapped[int]
    comment: Mapped[str] = mapped_column(String(2000), server_default="", default="")
