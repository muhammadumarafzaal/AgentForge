from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from sqlalchemy import func, or_, select

from agentforge.api.deployment_schemas import ApiKeyCreatedOut, ApiKeyIn, ApiKeyOut
from agentforge.api.deps import OrgContext, PageDep, require
from agentforge.api.key_auth import new_api_key, shown_prefix
from agentforge.api.routes.deployments import get_deployment
from agentforge.api.schemas import Page
from agentforge.core.errors import NotFound, Unprocessable
from agentforge.core.permissions import Permission
from agentforge.core.security import hash_token
from agentforge.models import ApiKey
from agentforge.services.audit import record_audit

router = APIRouter(prefix="/api-keys", tags=["API keys"])

ManageCtx = Annotated[OrgContext, Depends(require(Permission.API_ACCESS_MANAGE))]


def _audit(ctx: OrgContext, action: str, key: ApiKey) -> None:
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action=action,
        resource_type="api_key",
        resource_id=key.id,
        name=key.name,
        prefix=key.prefix,
    )


@router.get("")
async def list_api_keys(
    ctx: ManageCtx, page: PageDep, deployment_id: UUID | None = None
) -> Page[ApiKeyOut]:
    """With a deployment, lists every key that can call it."""
    query = select(ApiKey).where(ApiKey.organization_id == ctx.org_id)
    if deployment_id:
        query = query.where(
            or_(ApiKey.deployment_id == deployment_id, ApiKey.deployment_id.is_(None))
        )
    total = await ctx.session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await ctx.session.scalars(
        query.order_by(ApiKey.revoked_at.is_not(None), ApiKey.created_at.desc(), ApiKey.id)
        .limit(page.limit)
        .offset(page.offset)
    )
    return Page(
        items=[ApiKeyOut.model_validate(row) for row in rows],
        total=total or 0,
        limit=page.limit,
        offset=page.offset,
    )


@router.post("", status_code=201)
async def create_api_key(body: ApiKeyIn, ctx: ManageCtx) -> ApiKeyCreatedOut:
    if body.deployment_id is not None:
        await get_deployment(ctx, body.deployment_id)
    if body.expires_at is not None and body.expires_at <= datetime.now(UTC):
        raise Unprocessable("The expiry must be in the future.", code="invalid_expiry")
    secret = new_api_key()
    key = ApiKey(
        id=uuid4(),
        organization_id=ctx.org_id,
        name=body.name,
        prefix=shown_prefix(secret),
        key_hash=hash_token(secret),
        scopes=sorted(set(body.scopes)),
        deployment_id=body.deployment_id,
        requests_per_minute=body.requests_per_minute,
        expires_at=body.expires_at,
        created_by=ctx.user.id,
    )
    ctx.session.add(key)
    _audit(ctx, "api_key.created", key)
    await ctx.session.commit()
    await ctx.session.refresh(key)
    return ApiKeyCreatedOut(**ApiKeyOut.model_validate(key).model_dump(), key=secret)


@router.delete("/{key_id}", status_code=204)
async def revoke_api_key(key_id: UUID, ctx: ManageCtx) -> None:
    key = await ctx.session.scalar(
        select(ApiKey).where(ApiKey.id == key_id, ApiKey.organization_id == ctx.org_id)
    )
    if key is None:
        raise NotFound("API key not found.")
    if key.revoked_at is None:
        key.revoked_at = datetime.now(UTC)
        _audit(ctx, "api_key.revoked", key)
        await ctx.session.commit()
