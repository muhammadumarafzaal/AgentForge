from datetime import datetime, timedelta
from functools import lru_cache
from uuid import UUID

from arq.connections import ArqRedis
from redis.asyncio import ConnectionPool

from agentforge.core.config import get_settings


@lru_cache
def get_queue() -> ArqRedis:
    # Separate from get_redis(): arq needs undecoded responses.
    return ArqRedis(connection_pool=ConnectionPool.from_url(get_settings().redis_url))


async def enqueue_run(org_id: UUID, run_id: UUID) -> None:
    # The job id makes a repeated enqueue of the same run a no-op.
    await get_queue().enqueue_job("run_agent", str(org_id), str(run_id), _job_id=f"run:{run_id}")


async def enqueue_assistant(org_id: UUID, user_id: UUID, run_id: UUID) -> None:
    await get_queue().enqueue_job(
        "run_assistant", str(org_id), str(user_id), str(run_id), _job_id=f"assistant:{run_id}"
    )


async def enqueue_agent_resume(org_id: UUID, run_id: UUID, approval_id: UUID) -> None:
    await get_queue().enqueue_job(
        "resume_agent",
        str(org_id),
        str(run_id),
        str(approval_id),
        _job_id=f"run:{run_id}:{approval_id}",
    )


async def enqueue_workflow(org_id: UUID, run_id: UUID, reason: str) -> None:
    """Start or continue a workflow run. `reason` identifies the event, so it is queued once."""
    await get_queue().enqueue_job(
        "run_workflow", str(org_id), str(run_id), _job_id=f"workflow:{run_id}:{reason}"
    )


async def enqueue_experiment(org_id: UUID, experiment_id: UUID, stretch: int) -> None:
    await get_queue().enqueue_job(
        "run_experiment",
        str(org_id),
        str(experiment_id),
        _job_id=f"experiment:{experiment_id}:{stretch}",
    )


async def enqueue_export(org_id: UUID, export_id: UUID) -> None:
    await get_queue().enqueue_job(
        "export_data", str(org_id), str(export_id), _job_id=f"export:{export_id}"
    )


async def enqueue_expiry(org_id: UUID, approval_id: UUID, expires_at: datetime) -> None:
    await get_queue().enqueue_job(
        "expire_approval",
        str(org_id),
        str(approval_id),
        _job_id=f"approval:{approval_id}",
        # The database decides whether the time is up, and its clock may differ slightly.
        _defer_until=expires_at + timedelta(seconds=30),
    )


async def enqueue_ingestion(org_id: UUID, document_id: UUID, generation: int) -> None:
    await get_queue().enqueue_job(
        "ingest",
        str(org_id),
        str(document_id),
        generation,
        _job_id=f"ingest:{document_id}:{generation}",
    )
