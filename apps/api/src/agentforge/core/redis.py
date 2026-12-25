from dataclasses import dataclass
from functools import lru_cache

from redis.asyncio import Redis

from agentforge.core.config import get_settings
from agentforge.core.errors import RateLimited


@lru_cache
def get_redis() -> Redis:
    return Redis.from_url(get_settings().redis_url, decode_responses=True)


@dataclass(frozen=True)
class RateLimit:
    limit: int
    remaining: int
    reset_seconds: int

    @property
    def headers(self) -> dict[str, str]:
        return {
            "RateLimit-Limit": str(self.limit),
            "RateLimit-Remaining": str(self.remaining),
            "RateLimit-Reset": str(self.reset_seconds),
        }


async def enforce_rate_limit(
    scope: str, subject: str, *, limit: int, window_seconds: int
) -> RateLimit:
    """Fixed-window limiter. Raises RateLimited once `limit` is exceeded in the window."""
    key = f"ratelimit:{scope}:{subject}"
    async with get_redis().pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.expire(key, window_seconds, nx=True)
        pipe.ttl(key)
        count, _, ttl = await pipe.execute()
    state = RateLimit(limit, max(limit - count, 0), max(ttl, 1))
    if count > limit:
        raise RateLimited(
            "Too many requests. Try again shortly.",
            headers={"Retry-After": str(state.reset_seconds), **state.headers},
        )
    return state
