"""Changes that an assistant drafted, and the only place where one is carried out.

A proposal is stored once and never edited: the application role may only update its state. The
person confirms the fingerprint of what they saw, in a request of their own to the API. No tool of
an assistant can reach `confirm`. The change and the end of the proposal are one transaction, so it
happens at most once.
"""

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from pydantic import BaseModel, ValidationError
from sqlalchemy import select

from agentforge.api.deps import OrgContext
from agentforge.api.routes import agents, workflows
from agentforge.api.schemas import AgentIn, VersionIn
from agentforge.api.workflow_schemas import WorkflowIn, WorkflowVersionIn
from agentforge.assistants.toolkit import Turn
from agentforge.core.errors import Conflict, NotFound
from agentforge.core.security import seal, unseal
from agentforge.execution.actions import describe
from agentforge.models import AssistantProposal, ProposalKind, ProposalStatus
from agentforge.services.audit import record_audit

EXPIRES_IN = timedelta(hours=24)


class AgentChange(BaseModel):
    agent_id: UUID
    # The version that was edited. A newer one makes the proposal obsolete.
    base_version_id: UUID
    body: VersionIn


class WorkflowChange(BaseModel):
    workflow_id: UUID
    base_version_id: UUID
    body: WorkflowVersionIn


Payload = AgentIn | AgentChange | WorkflowIn | WorkflowChange

PAYLOADS: dict[ProposalKind, type[Payload]] = {
    ProposalKind.CREATE_AGENT: AgentIn,
    ProposalKind.SAVE_AGENT_VERSION: AgentChange,
    ProposalKind.CREATE_WORKFLOW: WorkflowIn,
    ProposalKind.SAVE_WORKFLOW_VERSION: WorkflowChange,
}


def _digest(kind: ProposalKind, payload: Payload) -> str:
    """Raises ToolError when the change is too long for a person to review."""
    return describe(kind, payload.model_dump(mode="json"), kind).digest


async def propose(
    ctx: OrgContext, turn: Turn, kind: ProposalKind, payload: Payload
) -> AssistantProposal:
    """Store a draft that has already been checked. Changes nothing else."""
    proposal = AssistantProposal(
        id=uuid4(),
        organization_id=turn.org_id,
        run_id=turn.run_id,
        user_id=turn.user_id,
        kind=kind,
        payload=seal(payload.model_dump_json().encode()),
        digest=_digest(kind, payload),
        status=ProposalStatus.PENDING,
        expires_at=datetime.now(UTC) + EXPIRES_IN,
    )
    ctx.session.add(proposal)
    await ctx.session.commit()
    return proposal


def state(proposal: AssistantProposal) -> ProposalStatus:
    pending = proposal.status is ProposalStatus.PENDING
    expired = pending and proposal.expires_at <= datetime.now(UTC)
    return ProposalStatus.EXPIRED if expired else proposal.status


def read_payload(proposal: AssistantProposal) -> Payload:
    try:
        return PAYLOADS[proposal.kind].model_validate(json.loads(unseal(proposal.payload)))
    except ValidationError:
        raise Conflict(
            "This proposal was made with an earlier version of AgentForge. Ask for a new one.",
            code="proposal_outdated",
        ) from None


async def get_proposal(
    ctx: OrgContext, proposal_id: UUID, *, lock: bool = False
) -> AssistantProposal:
    """A proposal belongs to the person it was made for. Nobody else can see or confirm it."""
    query = select(AssistantProposal).where(
        AssistantProposal.id == proposal_id,
        AssistantProposal.organization_id == ctx.org_id,
        AssistantProposal.user_id == ctx.user.id,
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    proposal = await ctx.session.scalar(query)
    if proposal is None:
        raise NotFound("Proposal not found.")
    return proposal


def _require_open(proposal: AssistantProposal) -> None:
    if state(proposal) is ProposalStatus.EXPIRED:
        raise Conflict("This proposal has expired. Ask for a new one.", code="proposal_expired")
    if proposal.status is not ProposalStatus.PENDING:
        raise Conflict("This proposal was already settled.", code="already_decided")


def _require_unchanged(latest: UUID, base: UUID) -> None:
    if latest != base:
        raise Conflict(
            "A newer version was saved after this was proposed. Ask for a new proposal that starts "
            "from it.",
            code="target_changed",
        )


async def _carry_out(ctx: OrgContext, payload: Payload) -> UUID:
    """Make the change with the functions behind the API, which check everything again. Returns the
    id of the agent or workflow. The caller commits."""
    match payload:
        case AgentIn():
            return (await agents.add_agent(ctx, payload)).id
        case WorkflowIn():
            return (await workflows.add_workflow(ctx, payload)).id
        case AgentChange(agent_id=agent_id):
            await agents.get_agent(ctx, agent_id, lock=True)
            latest = await agents.latest_version(ctx, agent_id)
            _require_unchanged(latest.id, payload.base_version_id)
            await agents.add_version(ctx, agent_id, payload.body)
            return agent_id
        case WorkflowChange(workflow_id=workflow_id):
            await workflows.get_workflow(ctx, workflow_id, lock=True)
            current = await workflows.latest_version(ctx, workflow_id)
            _require_unchanged(current.id, payload.base_version_id)
            await workflows.add_workflow_version(ctx, workflow_id, payload.body)
            return workflow_id


async def confirm(ctx: OrgContext, proposal_id: UUID, digest: str) -> AssistantProposal:
    """Carry out exactly what the person saw. Called only by the API, for the owner's own request.

    A change that is refused, for example because the name is taken, leaves the proposal open.
    """
    # The lock makes a second confirmation wait, and then find that this one is settled.
    proposal = await get_proposal(ctx, proposal_id, lock=True)
    _require_open(proposal)
    payload = read_payload(proposal)
    if not digest == proposal.digest == _digest(proposal.kind, payload):
        raise Conflict("This is not the change that was proposed.", code="proposal_changed")
    resource_id = await _carry_out(ctx, payload)
    proposal.status = ProposalStatus.CONFIRMED
    proposal.decided_at = datetime.now(UTC)
    proposal.resource_id = resource_id
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action="assistant.proposal_confirmed",
        resource_type="assistant_proposal",
        resource_id=proposal.id,
        kind=proposal.kind,
        changed=str(resource_id),
    )
    await ctx.session.commit()
    return proposal


async def dismiss(ctx: OrgContext, proposal_id: UUID) -> AssistantProposal:
    proposal = await get_proposal(ctx, proposal_id, lock=True)
    _require_open(proposal)
    proposal.status = ProposalStatus.DISMISSED
    proposal.decided_at = datetime.now(UTC)
    await ctx.session.commit()
    return proposal
