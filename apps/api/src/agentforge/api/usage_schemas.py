from datetime import date, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field

from agentforge.api.schemas import Input
from agentforge.services.usage import LimitName

Count = Annotated[int, Field(ge=1, le=1_000_000_000_000)]
SmallCount = Annotated[int, Field(ge=1, le=1_000_000_000)]


class LimitOut(BaseModel):
    name: LimitName
    used: Decimal
    # The limit that applies: the lower one of the plan's and the organization's own.
    limit: Decimal | None
    plan_limit: Decimal | None
    own_limit: Decimal | None
    percent: int | None
    resets_at: datetime | None


class PlanOut(BaseModel):
    key: str
    name: str


class UsageDayOut(BaseModel):
    day: date
    runs: int
    tokens: int
    cost_usd: Decimal


class AgentUsageOut(BaseModel):
    agent_id: UUID
    agent_name: str
    runs: int
    mock_runs: int
    tokens: int
    cost_usd: Decimal
    # Runs whose cost is unknown because a model has no price.
    unpriced_runs: int


class UsageOut(BaseModel):
    plan: PlanOut
    month_start: datetime
    month_ends: datetime
    limits: list[LimitOut]
    # Model calls of this month without a known price. A cost limit cannot count them.
    unpriced_calls: int
    daily: list[UsageDayOut]
    # Runs created this month in projects the caller can see, for the agents with the most runs.
    agents: list[AgentUsageOut]


class OwnLimitsIn(Input):
    """Replaces all limits. NULL removes one, which leaves that of the plan."""

    max_concurrent_runs: SmallCount | None
    max_daily_runs: SmallCount | None
    max_monthly_runs: SmallCount | None
    max_monthly_tokens: Count | None
    max_monthly_cost_usd: Annotated[Decimal | None, Field(gt=0, le=1_000_000_000, decimal_places=2)]
