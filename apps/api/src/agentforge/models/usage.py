from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy import BigInteger, ForeignKey, Index, Numeric, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from agentforge.models.base import Base, IdMixin, TenantMixin, TimestampMixin


class LimitsMixin:
    """Usage limits. NULL means that there is none."""

    max_concurrent_runs: Mapped[int | None]
    max_daily_runs: Mapped[int | None]
    max_monthly_runs: Mapped[int | None]
    max_monthly_tokens: Mapped[int | None] = mapped_column(BigInteger)
    max_monthly_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))


class Plan(LimitsMixin, TimestampMixin, Base):
    """Maintained by the operator with scripts/plans.py. The application can only read plans."""

    __tablename__ = "plans"
    __table_args__ = (
        Index("uq_plans_default", "is_default", unique=True, postgresql_where=text("is_default")),
    )

    key: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    # Applies to every organization without an assigned plan.
    is_default: Mapped[bool] = mapped_column(server_default=text("false"), default=False)


class OrganizationPlan(TenantMixin, IdMixin, Base):
    """Assigned by the operator. The application can only read it."""

    __tablename__ = "organization_plans"
    __table_args__ = (UniqueConstraint("organization_id"),)

    plan_id: Mapped[UUID] = mapped_column(ForeignKey("plans.id"), index=True)


class OrganizationQuota(LimitsMixin, TenantMixin, TimestampMixin, Base):
    """Limits that an organization sets for itself, below those of its plan."""

    __tablename__ = "organization_quotas"
    __table_args__ = (UniqueConstraint("organization_id"),)


class UsageDay(TenantMixin, IdMixin, Base):
    """What an organization used on one UTC day.

    A run counts on the day it was created, and tokens and cost on the day of the model call. Each
    count is written in the transaction that records the run or the call, so nothing counts twice.
    """

    __tablename__ = "usage_days"
    __table_args__ = (UniqueConstraint("organization_id", "day"),)

    day: Mapped[date]
    runs: Mapped[int] = mapped_column(server_default="0", default=0)
    input_tokens: Mapped[int] = mapped_column(BigInteger, server_default="0", default=0)
    output_tokens: Mapped[int] = mapped_column(BigInteger, server_default="0", default=0)
    # The sum of all known costs, and the number of calls whose cost is not known.
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(18, 8), server_default="0", default=0)
    unpriced_calls: Mapped[int] = mapped_column(server_default="0", default=0)
