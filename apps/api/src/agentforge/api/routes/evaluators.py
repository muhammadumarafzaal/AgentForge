from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import IntegrityError

from agentforge.api.deps import OrgContext, PageDep, require
from agentforge.api.evaluation_schemas import (
    EvaluatorIn,
    EvaluatorOut,
    EvaluatorVersionIn,
    EvaluatorVersionOut,
    MetricOut,
    ResourcePatch,
)
from agentforge.api.schemas import Page
from agentforge.core.errors import Conflict, Unprocessable
from agentforge.core.permissions import Permission
from agentforge.evaluation.evaluators import (
    EvaluatorConfig,
    Judge,
    SemanticSimilarity,
    metrics_of,
    parse_config,
)
from agentforge.evaluation.summary import Column
from agentforge.execution.config import AgentConfig, ModelSettings
from agentforge.gateway.types import CAPABILITIES
from agentforge.models import Evaluator, EvaluatorVersion, ModelProviderConfig
from agentforge.services.access import get_project
from agentforge.services.evaluation import apply_patch, audit, get_evaluator, visible
from agentforge.services.models import check_models

router = APIRouter(prefix="/evaluators", tags=["evaluation"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
WriteCtx = Annotated[OrgContext, Depends(require(Permission.EVALUATIONS_WRITE))]

_NAME_TAKEN = "An evaluator with this name already exists in the project."


def metric_out(column: Column) -> MetricOut:
    metric = column.metric
    return MetricOut(
        key=column.key,
        metric=metric.key,
        label=metric.label,
        unit=metric.unit,
        higher_is_better=metric.higher_is_better,
        evaluator_version_id=column.evaluator_version_id,
        evaluator_name=column.evaluator_name,
    )


def _version_out(version: EvaluatorVersion, name: str) -> EvaluatorVersionOut:
    config = parse_config(version.config)
    return EvaluatorVersionOut(
        id=version.id,
        evaluator_id=version.evaluator_id,
        number=version.number,
        config=config,
        metrics=[metric_out(Column(metric, version.id, name)) for metric in metrics_of(config)],
        created_at=version.created_at,
    )


async def _out(ctx: OrgContext, evaluators: list[Evaluator]) -> list[EvaluatorOut]:
    rows = await ctx.session.scalars(
        select(EvaluatorVersion)
        .where(EvaluatorVersion.evaluator_id.in_([e.id for e in evaluators]))
        .ext(distinct_on(EvaluatorVersion.evaluator_id))
        .order_by(EvaluatorVersion.evaluator_id, EvaluatorVersion.number.desc())
    )
    latest = {version.evaluator_id: version for version in rows}
    return [
        EvaluatorOut(
            id=evaluator.id,
            project_id=evaluator.project_id,
            name=evaluator.name,
            description=evaluator.description,
            created_at=evaluator.created_at,
            updated_at=evaluator.updated_at,
            archived_at=evaluator.archived_at,
            latest_version=_version_out(latest[evaluator.id], evaluator.name),
        )
        for evaluator in evaluators
    ]


async def _check(ctx: OrgContext, config: EvaluatorConfig) -> None:
    """Checks that need the database: the models exist here and can do what is asked."""
    if isinstance(config, Judge):
        settings = AgentConfig(model=ModelSettings(primary=config.model))
        await check_models(ctx.session, ctx.org_id, settings)
    elif isinstance(config, SemanticSimilarity):
        kind = await ctx.session.scalar(
            select(ModelProviderConfig.kind).where(
                ModelProviderConfig.id == config.model.provider_id,
                ModelProviderConfig.organization_id == ctx.org_id,
            )
        )
        if kind is None:
            raise Unprocessable("The embedding provider does not exist.", code="unknown_provider")
        if not CAPABILITIES[kind].embeddings:
            raise Unprocessable(
                f"The provider {kind} has no embeddings API. Choose another one.",
                code="unsupported_setting",
            )


def _version(
    ctx: OrgContext, evaluator_id: UUID, number: int, config: EvaluatorConfig
) -> EvaluatorVersion:
    return EvaluatorVersion(
        id=uuid4(),
        organization_id=ctx.org_id,
        evaluator_id=evaluator_id,
        number=number,
        config=config.model_dump(mode="json"),
        created_by=ctx.user.id,
    )


@router.get("")
async def list_evaluators(
    ctx: ReadCtx,
    page: PageDep,
    project_id: UUID | None = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
    archived: bool = False,
) -> Page[EvaluatorOut]:
    query = visible(ctx, Evaluator).where(
        Evaluator.archived_at.is_not(None) if archived else Evaluator.archived_at.is_(None)
    )
    if project_id:
        query = query.where(Evaluator.project_id == project_id)
    if q:
        query = query.where(Evaluator.name.icontains(q, autoescape=True))
    total = await ctx.session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await ctx.session.scalars(
        query.order_by(Evaluator.name, Evaluator.id).limit(page.limit).offset(page.offset)
    )
    return Page(
        items=await _out(ctx, list(rows)), total=total or 0, limit=page.limit, offset=page.offset
    )


@router.post("", status_code=201)
async def create_evaluator(body: EvaluatorIn, ctx: WriteCtx) -> EvaluatorOut:
    await get_project(ctx, body.project_id, active=True)
    await _check(ctx, body.config)
    evaluator = Evaluator(
        id=uuid4(),
        organization_id=ctx.org_id,
        project_id=body.project_id,
        name=body.name,
        description=body.description,
        created_by=ctx.user.id,
    )
    ctx.session.add(evaluator)
    try:
        await ctx.session.flush()
    except IntegrityError:
        raise Conflict(_NAME_TAKEN, code="name_taken") from None
    ctx.session.add(_version(ctx, evaluator.id, 1, body.config))
    audit(ctx, "evaluator.created", evaluator.id, name=body.name, type=body.config.type)
    await ctx.session.commit()
    await ctx.session.refresh(evaluator)
    return (await _out(ctx, [evaluator]))[0]


@router.get("/{evaluator_id}")
async def read_evaluator(evaluator_id: UUID, ctx: ReadCtx) -> EvaluatorOut:
    return (await _out(ctx, [await get_evaluator(ctx, evaluator_id)]))[0]


@router.patch("/{evaluator_id}")
async def update_evaluator(evaluator_id: UUID, body: ResourcePatch, ctx: WriteCtx) -> EvaluatorOut:
    evaluator = await get_evaluator(ctx, evaluator_id)
    await apply_patch(ctx, evaluator, body.model_dump(exclude_unset=True), "evaluator", _NAME_TAKEN)
    return (await _out(ctx, [evaluator]))[0]


@router.post("/{evaluator_id}/versions", status_code=201)
async def create_evaluator_version(
    evaluator_id: UUID, body: EvaluatorVersionIn, ctx: WriteCtx
) -> EvaluatorVersionOut:
    """Change the settings. Experiments that used an earlier version keep it."""
    evaluator = await get_evaluator(ctx, evaluator_id, lock=True)
    if evaluator.archived_at is not None:
        raise Conflict("Restore this evaluator before changing it.", code="archived")
    await _check(ctx, body.config)
    latest = await ctx.session.scalar(
        select(EvaluatorVersion)
        .where(EvaluatorVersion.evaluator_id == evaluator_id)
        .order_by(EvaluatorVersion.number.desc())
        .limit(1)
    )
    if latest is not None and parse_config(latest.config).type != body.config.type:
        raise Unprocessable("Create another evaluator to measure something else.")
    version = _version(ctx, evaluator_id, (latest.number if latest else 0) + 1, body.config)
    ctx.session.add(version)
    evaluator.updated_at = func.now()
    audit(ctx, "evaluator.version_created", evaluator_id, number=version.number)
    await ctx.session.commit()
    await ctx.session.refresh(version)
    return _version_out(version, evaluator.name)
