from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import IntegrityError

from agentforge.api.deps import OrgContext, PageDep, require
from agentforge.api.evaluation_schemas import (
    DatasetIn,
    DatasetOut,
    DatasetVersionDetailOut,
    DatasetVersionIn,
    DatasetVersionOut,
    ExampleOut,
    ImportPreviewOut,
    ResourcePatch,
    RowErrorOut,
    RunExampleIn,
    RunExampleOut,
)
from agentforge.api.routes.runs import visible_runs
from agentforge.api.schemas import Page
from agentforge.core.errors import AppError, Conflict, NotFound, Unprocessable
from agentforge.core.permissions import Permission
from agentforge.core.redis import enforce_rate_limit
from agentforge.evaluation.examples import (
    COLUMNS,
    MAX_EXAMPLES,
    MAX_FILE_BYTES,
    MEDIA_TYPES,
    Example,
    ExpectedTool,
    FileFormat,
    ImportRejected,
    parse_file,
    write_file,
)
from agentforge.models import (
    TERMINAL_STATUSES,
    AgentRun,
    CallStatus,
    Dataset,
    DatasetVersion,
    ToolExecution,
)
from agentforge.services.access import get_project
from agentforge.services.evaluation import (
    add_dataset_version,
    apply_patch,
    audit,
    get_dataset,
    latest_dataset_version,
    load_examples,
    to_example,
    visible,
)
from agentforge.services.run_privacy import output_private

router = APIRouter(prefix="/datasets", tags=["evaluation"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
WriteCtx = Annotated[OrgContext, Depends(require(Permission.EVALUATIONS_WRITE))]

_NAME_TAKEN = "A dataset with this name already exists in the project."


class FileTooLarge(AppError):
    status_code = 413
    code = "too_large"


async def _out(ctx: OrgContext, datasets: list[Dataset]) -> list[DatasetOut]:
    rows = await ctx.session.scalars(
        select(DatasetVersion)
        .where(DatasetVersion.dataset_id.in_([dataset.id for dataset in datasets]))
        .ext(distinct_on(DatasetVersion.dataset_id))
        .order_by(DatasetVersion.dataset_id, DatasetVersion.number.desc())
    )
    latest = {version.dataset_id: version for version in rows}
    return [
        DatasetOut(
            id=dataset.id,
            project_id=dataset.project_id,
            name=dataset.name,
            description=dataset.description,
            created_at=dataset.created_at,
            updated_at=dataset.updated_at,
            archived_at=dataset.archived_at,
            latest_version=DatasetVersionOut.model_validate(latest[dataset.id]),
        )
        for dataset in datasets
    ]


@router.get("")
async def list_datasets(
    ctx: ReadCtx,
    page: PageDep,
    project_id: UUID | None = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
    archived: bool = False,
) -> Page[DatasetOut]:
    query = visible(ctx, Dataset).where(
        Dataset.archived_at.is_not(None) if archived else Dataset.archived_at.is_(None)
    )
    if project_id:
        query = query.where(Dataset.project_id == project_id)
    if q:
        query = query.where(Dataset.name.icontains(q, autoescape=True))
    total = await ctx.session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await ctx.session.scalars(
        query.order_by(Dataset.updated_at.desc(), Dataset.id).limit(page.limit).offset(page.offset)
    )
    return Page(
        items=await _out(ctx, list(rows)), total=total or 0, limit=page.limit, offset=page.offset
    )


@router.post("", status_code=201)
async def create_dataset(body: DatasetIn, ctx: WriteCtx) -> DatasetOut:
    """Create a dataset. Its first version has no examples."""
    await get_project(ctx, body.project_id, active=True)
    dataset = Dataset(
        id=uuid4(),
        organization_id=ctx.org_id,
        project_id=body.project_id,
        name=body.name,
        description=body.description,
        created_by=ctx.user.id,
    )
    ctx.session.add(dataset)
    try:
        await ctx.session.flush()
    except IntegrityError:
        raise Conflict(_NAME_TAKEN, code="name_taken") from None
    await add_dataset_version(ctx, dataset, [], "")
    audit(ctx, "dataset.created", dataset.id, name=body.name)
    await ctx.session.commit()
    await ctx.session.refresh(dataset)
    return (await _out(ctx, [dataset]))[0]


async def _read_file(request: Request) -> bytes:
    data = bytearray()
    async for part in request.stream():
        data += part
        if len(data) > MAX_FILE_BYTES:
            raise FileTooLarge(f"A file can be at most {MAX_FILE_BYTES // 1_000_000} MB.")
    return bytes(data)


@router.post(
    "/import-preview",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
async def preview_import(format: FileFormat, request: Request, ctx: WriteCtx) -> ImportPreviewOut:
    """Read a file, sent as the raw request body, without saving anything.

    Rows with a problem are listed with the reason. The usable ones can be saved as a new version.
    """
    await enforce_rate_limit("dataset-imports", str(ctx.org_id), limit=60, window_seconds=60)
    await ctx.session.commit()
    data = await _read_file(request)
    try:
        parsed = parse_file(data, format)
    except ImportRejected as exc:
        raise Unprocessable(str(exc), code="unreadable_file") from None
    return ImportPreviewOut(
        examples=parsed.examples,
        errors=[RowErrorOut.model_validate(error) for error in parsed.errors],
        invalid_rows=parsed.invalid_rows,
    )


@router.get("/{dataset_id}")
async def read_dataset(dataset_id: UUID, ctx: ReadCtx) -> DatasetOut:
    return (await _out(ctx, [await get_dataset(ctx, dataset_id)]))[0]


@router.patch("/{dataset_id}")
async def update_dataset(dataset_id: UUID, body: ResourcePatch, ctx: WriteCtx) -> DatasetOut:
    dataset = await get_dataset(ctx, dataset_id)
    await apply_patch(ctx, dataset, body.model_dump(exclude_unset=True), "dataset", _NAME_TAKEN)
    return (await _out(ctx, [dataset]))[0]


@router.get("/{dataset_id}/versions")
async def list_versions(dataset_id: UUID, ctx: ReadCtx, page: PageDep) -> Page[DatasetVersionOut]:
    await get_dataset(ctx, dataset_id)
    query = select(DatasetVersion).where(DatasetVersion.dataset_id == dataset_id)
    total = await ctx.session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await ctx.session.scalars(
        query.order_by(DatasetVersion.number.desc()).limit(page.limit).offset(page.offset)
    )
    return Page(
        items=[DatasetVersionOut.model_validate(row) for row in rows],
        total=total or 0,
        limit=page.limit,
        offset=page.offset,
    )


async def _get_version(ctx: OrgContext, dataset_id: UUID, number: int) -> DatasetVersion:
    await get_dataset(ctx, dataset_id)
    version = await ctx.session.scalar(
        select(DatasetVersion).where(
            DatasetVersion.dataset_id == dataset_id, DatasetVersion.number == number
        )
    )
    if version is None:
        raise NotFound("Version not found.")
    return version


@router.get("/{dataset_id}/versions/{number}")
async def read_version(dataset_id: UUID, number: int, ctx: ReadCtx) -> DatasetVersionDetailOut:
    version = await _get_version(ctx, dataset_id, number)
    return DatasetVersionDetailOut(
        **DatasetVersionOut.model_validate(version).model_dump(),
        examples=[
            ExampleOut(id=row.id, position=row.position, **to_example(row).model_dump())
            for row in await load_examples(ctx.session, version.id)
        ],
    )


@router.post("/{dataset_id}/versions", status_code=201)
async def create_version(
    dataset_id: UUID, body: DatasetVersionIn, ctx: WriteCtx
) -> DatasetVersionOut:
    """Save the complete list of examples as the next version. Earlier ones never change."""
    dataset = await get_dataset(ctx, dataset_id, lock=True)
    if sum(len(example.model_dump_json()) for example in body.examples) > MAX_FILE_BYTES:
        raise FileTooLarge(f"A dataset can hold at most {MAX_FILE_BYTES // 1_000_000} MB.")
    latest = await latest_dataset_version(ctx.session, dataset_id)
    if latest.number != body.base_version:
        raise Conflict(
            f"Someone saved version {latest.number} in the meantime. Reload it before saving.",
            code="version_conflict",
        )
    version = await add_dataset_version(ctx, dataset, body.examples, body.note)
    audit(ctx, "dataset.version_created", dataset.id, number=version.number)
    await ctx.session.commit()
    await ctx.session.refresh(version)
    return DatasetVersionOut.model_validate(version)


@router.post("/{dataset_id}/examples", status_code=201)
async def add_example_from_run(
    dataset_id: UUID, body: RunExampleIn, ctx: WriteCtx
) -> RunExampleOut:
    """Save a new version with one more example, taken from a finished run.

    Everyone with access to the project can read a dataset, so nothing that the run produced from
    restricted documents or personal memory is copied, even for the person who started it.
    """
    dataset = await get_dataset(ctx, dataset_id, lock=True)
    row = (
        await ctx.session.execute(
            visible_runs(ctx)
            .where(AgentRun.id == body.run_id)
            .with_only_columns(AgentRun, output_private(ctx.org_id))
        )
    ).one_or_none()
    if row is None:
        raise NotFound("Run not found.")
    run, private = row
    if run.project_id != dataset.project_id:
        raise Unprocessable("The run belongs to another project than the dataset.")
    if run.status not in TERMINAL_STATUSES:
        raise Conflict("Wait until the run has finished.", code="not_finished")
    if private and run.node_execution_id is not None:
        # Inside a workflow, the input is made of what earlier steps produced.
        raise Conflict(
            "The input of this run comes from documents or memory that not everyone may read.",
            code="private_run",
        )
    tools = None
    if body.include_tools and not private:
        calls = await ctx.session.scalars(
            select(ToolExecution)
            .where(ToolExecution.run_id == run.id, ToolExecution.status == CallStatus.SUCCEEDED)
            .order_by(ToolExecution.started_at, ToolExecution.created_at)
        )
        tools = [ExpectedTool(name=call.tool_name, arguments=call.arguments) for call in calls]
    answer = run.output if body.include_output and not private else None
    latest = await latest_dataset_version(ctx.session, dataset_id)
    examples = [to_example(row) for row in await load_examples(ctx.session, latest.id)]
    if len(examples) >= MAX_EXAMPLES:
        raise Conflict(f"A dataset can hold at most {MAX_EXAMPLES:,} examples.", code="full")
    try:
        example = Example(
            input=run.input,
            expected_output=body.expected_output or answer or None,
            expected_tools=tools,
            tags=body.tags,
        )
    except ValueError:
        raise Unprocessable("This run is too large to become an example.") from None
    version = await add_dataset_version(
        ctx, dataset, [*examples, example], "Added an example from a run"
    )
    audit(ctx, "dataset.version_created", dataset.id, number=version.number, run_id=str(run.id))
    await ctx.session.commit()
    await ctx.session.refresh(version)
    return RunExampleOut(
        version=DatasetVersionOut.model_validate(version),
        left_out_private=private and (body.include_output or body.include_tools),
    )


@router.get("/{dataset_id}/versions/{number}/export", response_class=Response)
async def export_version(
    dataset_id: UUID, number: int, format: FileFormat, ctx: ReadCtx
) -> Response:
    """Download the examples in a form that can be imported again."""
    version = await _get_version(ctx, dataset_id, number)
    rows = [
        to_example(row).model_dump(mode="json")
        for row in await load_examples(ctx.session, version.id)
    ]
    return Response(
        write_file(format, list(COLUMNS), rows),
        media_type=MEDIA_TYPES[format],
        headers={"Content-Disposition": f'attachment; filename="dataset-v{number}.{format}"'},
    )
