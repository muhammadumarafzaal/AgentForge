from functools import lru_cache

from redis.asyncio import Redis

from agentforge.core.config import get_settings
from agentforge.core.errors import RateLimited


@lru_cache
def get_redis() -> Redis:
    return Redis.from_url(get_settings().redis_url, decode_responses=True)


async def enforce_rate_limit(scope: str, subject: str, *, limit: int, window_seconds: int) -> None:
    """Fixed-window limiter. Raises RateLimited once `limit` is exceeded in the window."""
    key = f"ratelimit:{scope}:{subject}"
    async with get_redis().pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.expire(key, window_seconds, nx=True)
        pipe.ttl(key)
        count, _, ttl = await pipe.execute()
    if count > limit:
        raise RateLimited(
            "Too many requests. Try again shortly.", headers={"Retry-After": str(max(ttl, 1))}
        )
