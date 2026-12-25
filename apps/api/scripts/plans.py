"""Show plans, change their limits, and assign them to organizations.

This is for operators: it uses the owner role, because the application itself can only read plans.

    uv run python scripts/plans.py list
    uv run python scripts/plans.py set team --max-daily-runs 5000 --max-monthly-tokens none
    uv run python scripts/plans.py default free
    uv run python scripts/plans.py assign ORGANIZATION_ID team
"""

import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from agentforge.core.config import get_settings
from agentforge.models import Organization, OrganizationPlan, Plan
from agentforge.services.usage import LimitName


class PlanError(Exception):
    pass


async def _find(session: AsyncSession, key: str) -> Plan:
    plan = await session.scalar(select(Plan).where(Plan.key == key))
    if plan is None:
        raise PlanError(f"There is no plan {key!r}.")
    return plan


async def show(session: AsyncSession, _: argparse.Namespace) -> None:
    for plan in await session.scalars(select(Plan).order_by(Plan.key)):
        print(f"{plan.key}: {plan.name}{' (default)' if plan.is_default else ''}")
        for name in LimitName:
            limit = getattr(plan, name)
            print(f"  {name}: {'none' if limit is None else f'{limit:,}'}")


async def change(session: AsyncSession, args: argparse.Namespace) -> None:
    plan = await session.scalar(select(Plan).where(Plan.key == args.plan))
    if plan is None:
        plan = Plan(key=args.plan, name=args.name or args.plan)
        session.add(plan)
    given = {name: value for name, value in vars(args).items() if name in {"name", *LimitName}}
    for name, value in given.items():
        setattr(plan, name, value)


async def make_default(session: AsyncSession, args: argparse.Namespace) -> None:
    plan = await _find(session, args.plan)
    await session.execute(update(Plan).where(Plan.is_default).values(is_default=False))
    plan.is_default = True


async def assign(session: AsyncSession, args: argparse.Namespace) -> None:
    plan = await _find(session, args.plan)
    if await session.get(Organization, args.organization) is None:
        raise PlanError(f"There is no organization {args.organization}.")
    await session.execute(
        insert(OrganizationPlan)
        .values(id=uuid4(), organization_id=args.organization, plan_id=plan.id)
        .on_conflict_do_update(
            index_elements=[OrganizationPlan.organization_id], set_={"plan_id": plan.id}
        )
    )


def _limit(kind: Callable[[str], int | Decimal]) -> Callable[[str], int | Decimal | None]:
    def parse(value: str) -> int | Decimal | None:
        return None if value == "none" else kind(value)

    parse.__name__ = "limit"
    return parse


def parse_arguments(arguments: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Show, change and assign plans.")
    commands = parser.add_subparsers(required=True)
    commands.add_parser("list").set_defaults(run=show)
    editing = commands.add_parser("set", help="Create or change a plan. 'none' removes a limit.")
    editing.set_defaults(run=change)
    editing.add_argument("plan")
    editing.add_argument("--name", default=argparse.SUPPRESS)
    for name in LimitName:
        kind = Decimal if name is LimitName.MONTHLY_COST else int
        option = f"--{name.replace('_', '-')}"
        editing.add_argument(option, dest=name, type=_limit(kind), default=argparse.SUPPRESS)
    default = commands.add_parser("default", help="Use a plan for organizations without one.")
    default.set_defaults(run=make_default)
    default.add_argument("plan")
    assigning = commands.add_parser("assign", help="Give an organization a plan.")
    assigning.set_defaults(run=assign)
    assigning.add_argument("organization", type=UUID)
    assigning.add_argument("plan")
    return parser.parse_args(arguments)


async def main(arguments: list[str]) -> None:
    args = parse_arguments(arguments)
    run: Callable[[AsyncSession, argparse.Namespace], Awaitable[None]] = args.run
    engine = create_async_engine(get_settings().owner_dsn, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            await run(session, args)
            await session.commit()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(main(sys.argv[1:]))
    except PlanError as error:
        sys.exit(str(error))
