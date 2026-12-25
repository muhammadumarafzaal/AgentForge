"""Lookups for the evaluation routes. All of them follow the visibility of the project."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Select, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.api.deps import OrgContext
from agentforge.core.errors import Conflict, NotFound
from agentforge.evaluation.examples import Example
from agentforge.models import (
    Dataset,
    DatasetExample,
    DatasetVersion,
    Evaluator,
    Experiment,
    Project,
)
from agentforge.services.access import visible_projects
from agentforge.services.audit import record_audit


def audit(ctx: OrgContext, action: str, resource_id: UUID, **details: object) -> None:
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action=action,
        resource_type=action.split(".")[0],
        resource_id=resource_id,
        **details,
    )


def visible(ctx: OrgContext, model: Any) -> Select[Any]:
    """Rows of a table with a project_id that the caller may see."""
    projects = visible_projects(ctx).with_only_columns(Project.id)
    return select(model).where(model.organization_id == ctx.org_id, model.project_id.in_(projects))


async def get_dataset(ctx: OrgContext, dataset_id: UUID, *, lock: bool = False) -> Dataset:
    query = visible(ctx, Dataset).where(Dataset.id == dataset_id)
    dataset = await ctx.session.scalar(query.with_for_update() if lock else query)
    if dataset is None:
        raise NotFound("Dataset not found.")
    return dataset


async def get_evaluator(ctx: OrgContext, evaluator_id: UUID, *, lock: bool = False) -> Evaluator:
    query = visible(ctx, Evaluator).where(Evaluator.id == evaluator_id)
    evaluator = await ctx.session.scalar(query.with_for_update() if lock else query)
    if evaluator is None:
        raise NotFound("Evaluator not found.")
    return evaluator


async def get_experiment(ctx: OrgContext, experiment_id: UUID, *, lock: bool = False) -> Experiment:
    query = visible(ctx, Experiment).where(Experiment.id == experiment_id)
    experiment = await ctx.session.scalar(query.with_for_update() if lock else query)
    if experiment is None:
        raise NotFound("Experiment not found.")
    return experiment


async def latest_dataset_version(session: AsyncSession, dataset_id: UUID) -> DatasetVersion:
    version = await session.scalar(
        select(DatasetVersion)
        .where(DatasetVersion.dataset_id == dataset_id)
        .order_by(DatasetVersion.number.desc())
        .limit(1)
    )
    if version is None:
        raise NotFound("This dataset has no version.")
    return version


async def load_examples(session: AsyncSession, version_id: UUID) -> list[DatasetExample]:
    return list(
        await session.scalars(
            select(DatasetExample)
            .where(DatasetExample.dataset_version_id == version_id)
            .order_by(DatasetExample.position)
        )
    )


def to_example(row: DatasetExample) -> Example:
    return Example.model_validate(
        {
            "input": row.input,
            "expected_output": row.expected_output,
            "expected_tools": row.expected_tools,
            "expected_sources": row.expected_sources,
            "tags": row.tags,
            "metadata": row.attributes,
        }
    )


async def add_dataset_version(
    ctx: OrgContext, dataset: Dataset, examples: list[Example], note: str
) -> DatasetVersion:
    """Add the next version to the transaction. The caller holds a lock on the dataset."""
    if dataset.archived_at is not None:
        raise Conflict("Restore this dataset before changing it.", code="archived")
    latest = await ctx.session.scalar(
        select(func.max(DatasetVersion.number)).where(DatasetVersion.dataset_id == dataset.id)
    )
    version = DatasetVersion(
        id=uuid4(),
        organization_id=ctx.org_id,
        dataset_id=dataset.id,
        number=(latest or 0) + 1,
        note=note,
        example_count=len(examples),
        created_by=ctx.user.id,
    )
    ctx.session.add(version)
    # The examples refer to the version, and the models have no relationships that would order them.
    await ctx.session.flush()
    ctx.session.add_all(
        DatasetExample(
            organization_id=ctx.org_id,
            dataset_version_id=version.id,
            position=position,
            input=example.input,
            expected_output=example.expected_output,
            expected_tools=None
            if example.expected_tools is None
            else [tool.model_dump() for tool in example.expected_tools],
            expected_sources=example.expected_sources,
            tags=example.tags,
            attributes=example.metadata,
        )
        for position, example in enumerate(examples, 1)
    )
    dataset.updated_at = func.now()
    return version


async def apply_patch(
    ctx: OrgContext,
    resource: Dataset | Evaluator,
    changes: dict[str, Any],
    kind: str,
    name_taken: str,
) -> None:
    """Rename, describe, archive or restore. Commits."""
    archived = changes.pop("archived", None)
    for field, value in changes.items():
        if value is not None:
            setattr(resource, field, value)
    if archived is not None:
        resource.archived_at = datetime.now(UTC) if archived else None
        changes["archived"] = archived
    audit(ctx, f"{kind}.updated", resource.id, **changes)
    try:
        await ctx.session.commit()
    except IntegrityError:
        raise Conflict(name_taken, code="name_taken") from None
    await ctx.session.refresh(resource)
