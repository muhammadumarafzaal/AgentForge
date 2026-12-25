"""Executes an experiment: every example with every agent version, then the evaluators.

A job works for a short stretch and queues the next one, so a long experiment never keeps other
work out of the worker. The experiment holds a lease while a job executes it. Whatever a lost
worker left behind is settled by the job that takes over.
"""

import asyncio
import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import structlog
from sqlalchemy import ColumnElement, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.core.db import session_scope
from agentforge.evaluation.evaluators import EvaluatorConfig, parse_config
from agentforge.evaluation.scoring import Providers, load_evidence, score
from agentforge.evaluation.summary import gate_verdict
from agentforge.execution import events
from agentforge.execution.queue import enqueue_experiment
from agentforge.execution.runner import RunExecutor
from agentforge.models import (
    AgentRun,
    AgentVersion,
    DatasetExample,
    EvaluationScore,
    EvaluatorVersion,
    Experiment,
    ExperimentEvaluator,
    ExperimentResult,
    ExperimentStatus,
    ExperimentVariant,
    ResultStatus,
    RunStatus,
    ScoreStatus,
)
from agentforge.services.approvals import cancel_idle_agent_run
from agentforge.services.runs import submit_run
from agentforge.services.usage import LimitName, QuotaExceeded

log = structlog.get_logger()

LEASE = timedelta(seconds=60)
_RENEW_SECONDS = 20
_POLL_SECONDS = 0.5
# Between two tries to start a run while the organization has too many in progress.
_BUSY_SECONDS = 2
# After this time a job starts nothing new. Together with the longest agent run (900 s) it stays
# below the time limit of a job.
_STRETCH_SECONDS = 30
# Runs of all experiments that one worker executes at the same time.
_SLOTS = asyncio.Semaphore(8)

_OPEN = (ResultStatus.PENDING, ResultStatus.RUNNING)
ACTIVE = (ExperimentStatus.QUEUED, ExperimentStatus.RUNNING)


class _LeaseLost(Exception):
    """Another worker took the experiment over, so this one must not touch it any more."""


def is_idle() -> ColumnElement[bool]:
    """Whether no worker executes the experiment."""
    return or_(Experiment.lease_expires_at.is_(None), Experiment.lease_expires_at < func.now())


def stalled(experiment: Experiment) -> bool:
    """Whether the worker disappeared. Between two jobs an experiment has no lease for a moment."""
    seen = experiment.lease_expires_at or experiment.updated_at + LEASE
    return experiment.status is ExperimentStatus.RUNNING and seen < datetime.now(UTC)


async def start_run(
    session: AsyncSession, experiment: Experiment, result: ExperimentResult
) -> UUID:
    """Add the agent run for one example. It acts for the person who started the experiment.

    Raises QuotaExceeded. The caller commits the run and executes it.
    """
    version = await session.scalar(
        select(AgentVersion)
        .join(ExperimentVariant, ExperimentVariant.agent_version_id == AgentVersion.id)
        .where(ExperimentVariant.id == result.variant_id)
    )
    example = await session.get_one(DatasetExample, result.example_id)
    assert version is not None  # noqa: S101 - a foreign key guarantees it
    run = AgentRun(
        id=uuid4(),
        organization_id=experiment.organization_id,
        project_id=experiment.project_id,
        agent_id=version.agent_id,
        agent_version_id=version.id,
        experiment_id=experiment.id,
        trace_id=uuid4().hex,
        status=RunStatus.QUEUED,
        input=example.input,
        created_by=experiment.created_by,
    )
    return await submit_run(session, run, queue=False)


@dataclass(frozen=True)
class _Claimed:
    concurrency: int
    stretch: int
    message: str | None
    evaluators: dict[UUID, EvaluatorConfig]


class ExperimentExecutor:
    def __init__(
        self,
        org_id: UUID,
        experiment_id: UUID,
        providers: Providers = Providers(),
        *,
        stretch_seconds: float = _STRETCH_SECONDS,
    ) -> None:
        self.org_id = org_id
        self.experiment_id = experiment_id
        self._providers = providers
        self._until = time.monotonic() + stretch_seconds
        self._claim = uuid4()
        self._evaluators: dict[UUID, EvaluatorConfig] = {}
        self._cancelled = False
        # Why a quota keeps the experiment from starting more runs.
        self._paused: str | None = None
        self._message: str | None = None
        # The agent runs in progress.
        self._active: set[UUID] = set()

    async def execute(self) -> None:
        claimed = await self._take()
        if claimed is None:
            return
        self._evaluators = claimed.evaluators
        self._message = claimed.message
        await events.publish(self.experiment_id, "run.started")
        try:
            await self._work(claimed.concurrency)
            await self._settle(claimed.stretch)
        except _LeaseLost:
            log.warning("experiment_lease_lost", experiment_id=str(self.experiment_id))
        except asyncio.CancelledError:
            # The worker is shutting down. The queue delivers the job to another one.
            await asyncio.shield(self._release())
            raise
        except Exception:
            log.exception("experiment_crashed", experiment_id=str(self.experiment_id))
            await self._end(ExperimentStatus.FAILED, "The experiment stopped unexpectedly.")

    async def _take(self) -> _Claimed | None:
        async with session_scope(org_id=self.org_id) as session:
            experiment = await session.scalar(
                update(Experiment)
                .where(
                    Experiment.id == self.experiment_id,
                    Experiment.status.in_(ACTIVE),
                    is_idle(),
                )
                .values(
                    status=ExperimentStatus.RUNNING,
                    claim=self._claim,
                    lease_expires_at=func.now() + LEASE,
                    started_at=func.coalesce(Experiment.started_at, func.now()),
                )
                .returning(Experiment)
            )
            if experiment is None:
                return None
            rows = await session.execute(
                select(EvaluatorVersion.id, EvaluatorVersion.config)
                .join(
                    ExperimentEvaluator,
                    ExperimentEvaluator.evaluator_version_id == EvaluatorVersion.id,
                )
                .where(ExperimentEvaluator.experiment_id == self.experiment_id)
                .order_by(ExperimentEvaluator.position)
            )
            evaluators = {version_id: parse_config(config) for version_id, config in rows}
            await session.commit()
        return _Claimed(
            experiment.concurrency, experiment.stretch, experiment.status_message, evaluators
        )

    async def _work(self, concurrency: int) -> None:
        async with session_scope(org_id=self.org_id) as session:
            open_results = await session.scalars(
                select(ExperimentResult.id)
                .join(DatasetExample, DatasetExample.id == ExperimentResult.example_id)
                .join(ExperimentVariant, ExperimentVariant.id == ExperimentResult.variant_id)
                .where(
                    ExperimentResult.experiment_id == self.experiment_id,
                    ExperimentResult.status.in_(_OPEN),
                )
                # What a lost worker left running comes first.
                .order_by(
                    ExperimentResult.status == ResultStatus.PENDING,
                    DatasetExample.position,
                    ExperimentVariant.position,
                )
            )
            queue = deque(open_results)
        renew_at = time.monotonic() + _RENEW_SECONDS
        workers = [asyncio.create_task(self._drain(queue)) for _ in range(concurrency)]
        try:
            while not all(worker.done() for worker in workers):
                await asyncio.wait(workers, timeout=_POLL_SECONDS)
                if not self._cancelled and await events.cancel_requested(self.experiment_id):
                    self._cancelled = True
                    for run_id in list(self._active):
                        await events.request_cancel(run_id)
                if time.monotonic() >= renew_at:
                    await self._renew()
                    renew_at = time.monotonic() + _RENEW_SECONDS
            for worker in workers:
                worker.result()
        finally:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)

    async def _drain(self, queue: deque[UUID]) -> None:
        while True:
            async with _SLOTS:
                # What is left stays open for the next job.
                if not queue or self._cancelled or self._paused or self._late():
                    return
                result_id = queue.popleft()
                try:
                    status = await self._process(result_id)
                except QuotaExceeded as exc:
                    queue.appendleft(result_id)
                    status = ResultStatus.PENDING
                    if exc.details["limit"] is not LimitName.CONCURRENT_RUNS:
                        self._paused = exc.message
                        return
                except _LeaseLost:
                    raise
                except Exception:
                    log.exception("example_crashed", result_id=str(result_id))
                    error = ("internal_error", "The example could not be evaluated.")
                    status = await self._finish_result(result_id, ResultStatus.FAILED, error)
            if status is ResultStatus.PENDING:
                if not self._active:
                    await self._tell("Waiting until other runs of this organization finish.")
                await asyncio.sleep(_BUSY_SECONDS)
            elif status not in _OPEN:
                await events.publish(
                    self.experiment_id, "example.finished", result_id=result_id, status=status
                )

    async def _tell(self, message: str | None) -> None:
        if message != self._message:
            self._message = message
            await self._update(status_message=message)
            await events.publish(self.experiment_id, "status.changed")

    def _late(self) -> bool:
        return time.monotonic() >= self._until

    async def _process(self, result_id: UUID) -> ResultStatus:
        """Run and evaluate one example. Repeating this after a crash goes on where it stopped."""
        async with session_scope(org_id=self.org_id) as session:
            result = await session.get_one(ExperimentResult, result_id)
            if result.run_id is None:
                experiment = await session.get_one(Experiment, self.experiment_id)
                result.run_id = await start_run(session, experiment, result)
            run_id = result.run_id
            result.status = ResultStatus.RUNNING
            await session.commit()
        self._active.add(run_id)
        try:
            await self._tell(None)
            if self._cancelled:
                await events.request_cancel(run_id)
            # Does nothing when the run has already ended, and fails it when its worker was lost.
            await RunExecutor(self.org_id, run_id, self._providers.model).execute()
        finally:
            self._active.discard(run_id)

        async with session_scope(org_id=self.org_id) as session:
            stopped = await cancel_idle_agent_run(session, run_id)
            await session.commit()
            run = await session.get_one(AgentRun, run_id)
        if stopped:
            await events.publish(run_id, "run.cancelled")
        if run.status is RunStatus.SUCCEEDED:
            return await self._evaluate(result_id, run)
        if run.status is RunStatus.FAILED:
            error = (run.error_code or "failed", run.error_message or "The run failed.")
            return await self._finish_result(result_id, ResultStatus.FAILED, error)
        if stopped and not self._cancelled:
            error = (
                "needs_approval",
                "The agent asked for an approval. Experiments do not wait for people, so the run "
                "was stopped.",
            )
            return await self._finish_result(result_id, ResultStatus.NEEDS_APPROVAL, error)
        return await self._finish_result(result_id, ResultStatus.CANCELLED)

    async def _evaluate(self, result_id: UUID, run: AgentRun) -> ResultStatus:
        async with session_scope(org_id=self.org_id) as session:
            result = await session.get_one(ExperimentResult, result_id)
            example = await session.get_one(DatasetExample, result.example_id)
            evidence = await load_evidence(session, result_id, run, example)
            done = set(
                await session.scalars(
                    select(EvaluationScore.evaluator_version_id).where(
                        EvaluationScore.result_id == result_id
                    )
                )
            )
        for version_id, config in self._evaluators.items():
            if version_id in done:
                continue
            if self._cancelled:
                return await self._finish_result(result_id, ResultStatus.CANCELLED)
            if self._late():
                return ResultStatus.RUNNING
            scores = await score(version_id, config, evidence, self._providers)
            async with session_scope(org_id=self.org_id) as session:
                session.add_all(scores)
                await session.commit()
        return await self._finish_result(result_id, ResultStatus.SUCCEEDED)

    async def _finish_result(
        self, result_id: UUID, status: ResultStatus, error: tuple[str, str] | None = None
    ) -> ResultStatus:
        code, message = error or (None, None)
        async with session_scope(org_id=self.org_id) as session:
            await session.execute(
                update(ExperimentResult)
                .where(ExperimentResult.id == result_id)
                .values(
                    status=status, error_code=code, error_message=message, finished_at=func.now()
                )
            )
            await session.commit()
        return status

    async def _renew(self) -> None:
        await self._update(lease_expires_at=func.now() + LEASE)

    async def _release(self) -> None:
        await self._update(lease_expires_at=None, claim=None)

    async def _update(self, **values: object) -> None:
        """Change the experiment, provided that this job still holds it."""
        async with session_scope(org_id=self.org_id) as session:
            held = await session.scalar(
                update(Experiment)
                .where(Experiment.id == self.experiment_id, Experiment.claim == self._claim)
                .values(**values)
                .returning(Experiment.id)
            )
            await session.commit()
        if held is None:
            raise _LeaseLost

    async def _settle(self, stretch: int) -> None:
        """Finish the experiment, or hand over what is left to the next job."""
        async with session_scope(org_id=self.org_id) as session:
            left = await session.scalar(
                select(func.count()).where(
                    ExperimentResult.experiment_id == self.experiment_id,
                    ExperimentResult.status.in_(_OPEN),
                )
            )
        if self._cancelled or (left and await events.cancel_requested(self.experiment_id)):
            await self._end(ExperimentStatus.CANCELLED)
        elif left and self._paused:
            await self._end(ExperimentStatus.PAUSED, self._paused)
        elif left:
            await self._update(lease_expires_at=None, claim=None, stretch=stretch + 1)
            try:
                await enqueue_experiment(self.org_id, self.experiment_id, stretch + 1)
            except Exception:
                # It then counts as stalled, and the person can resume it.
                log.exception("experiment_not_queued", experiment_id=str(self.experiment_id))
        else:
            async with session_scope(org_id=self.org_id) as session:
                passed = await gate_verdict(session, self.experiment_id)
            await self._end(ExperimentStatus.COMPLETED, passed=passed)

    async def _end(
        self, status: ExperimentStatus, message: str | None = None, *, passed: bool | None = None
    ) -> None:
        if status is ExperimentStatus.CANCELLED:
            async with session_scope(org_id=self.org_id) as session:
                await cancel_open_results(session, self.experiment_id)
                await session.commit()
        await self._update(
            status=status,
            status_message=message,
            passed=passed,
            lease_expires_at=None,
            claim=None,
            finished_at=func.now(),
        )
        await publish_end(self.experiment_id, status)
        log.info("experiment_finished", experiment_id=str(self.experiment_id), status=status)


# Clients follow experiments like runs, so the closing events have the same names.
CLOSING_EVENTS = {
    ExperimentStatus.COMPLETED: "run.succeeded",
    ExperimentStatus.FAILED: "run.failed",
    ExperimentStatus.CANCELLED: "run.cancelled",
    ExperimentStatus.PAUSED: "run.cancelled",
}


async def publish_end(experiment_id: UUID, status: ExperimentStatus) -> None:
    await events.publish(experiment_id, CLOSING_EVENTS[status])


async def cancel_open_results(session: AsyncSession, experiment_id: UUID) -> None:
    await session.execute(
        update(ExperimentResult)
        .where(ExperimentResult.experiment_id == experiment_id, ExperimentResult.status.in_(_OPEN))
        .values(status=ResultStatus.CANCELLED, finished_at=func.now())
    )


async def stop_idle(session: AsyncSession, experiment_id: UUID) -> bool:
    """Cancel an experiment that no worker executes. Returns False when one does."""
    stopped = await session.scalar(
        update(Experiment)
        .where(Experiment.id == experiment_id, Experiment.status.in_(ACTIVE), is_idle())
        .values(
            status=ExperimentStatus.CANCELLED,
            status_message=None,
            claim=None,
            lease_expires_at=None,
            finished_at=func.now(),
        )
        .returning(Experiment.id)
    )
    if stopped is None:
        return False
    await cancel_open_results(session, experiment_id)
    # Only a lost worker leaves runs behind.
    of_experiment = AgentRun.experiment_id == experiment_id
    waiting = await session.scalars(
        select(AgentRun.id).where(
            of_experiment, AgentRun.status.in_([RunStatus.QUEUED, RunStatus.WAITING_APPROVAL])
        )
    )
    for run_id in list(waiting):
        await cancel_idle_agent_run(session, run_id)
    await session.execute(
        update(AgentRun)
        .where(of_experiment, AgentRun.status == RunStatus.RUNNING)
        .values(
            status=RunStatus.FAILED,
            error_code="worker_lost",
            error_message="The worker stopped before the run finished.",
            finished_at=func.now(),
        )
    )
    return True


async def reopen_results(session: AsyncSession, experiment_id: UUID, *, retry_failed: bool) -> int:
    """Open cancelled results again, and failed ones on request. Returns how many are open now.

    A run that succeeded is kept, so only what is missing is repeated.
    """
    of_experiment = ExperimentResult.experiment_id == experiment_id
    reopened = ExperimentResult.status == ResultStatus.CANCELLED
    if retry_failed:
        unscored = await session.scalars(
            delete(EvaluationScore)
            .where(
                EvaluationScore.result_id.in_(select(ExperimentResult.id).where(of_experiment)),
                EvaluationScore.status == ScoreStatus.FAILED,
            )
            .returning(EvaluationScore.result_id)
            .execution_options(synchronize_session=False)
        )
        reopened = or_(
            reopened,
            ExperimentResult.status.in_([ResultStatus.FAILED, ResultStatus.NEEDS_APPROVAL]),
            ExperimentResult.id.in_(set(unscored)),
        )
    succeeded_run = (
        select(AgentRun.id)
        .where(AgentRun.id == ExperimentResult.run_id, AgentRun.status == RunStatus.SUCCEEDED)
        .scalar_subquery()
    )
    await session.execute(
        update(ExperimentResult)
        .where(of_experiment, reopened)
        .values(
            status=ResultStatus.PENDING,
            run_id=succeeded_run,
            error_code=None,
            error_message=None,
            finished_at=None,
        )
        .execution_options(synchronize_session=False)
    )
    left = await session.scalar(
        select(func.count()).where(of_experiment, ExperimentResult.status.in_(_OPEN))
    )
    return left or 0
