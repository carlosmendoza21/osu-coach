"""Limits on what one visitor may ask for: coaching reports per hour.

A report is the costly request (with an LLM it takes time and may cost money), so each
visitor gets REPORTS_PER_HOUR of them, counted in Redis with the same sliding window as
the osu! rate limit. A visitor is an IP address: in production the API sees each
visitor's own one, as Caddy passes it on (uvicorn's --proxy-headers). 0 means no limit,
the default for development.
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from redis.asyncio import Redis

from osu_coach.config import Settings, get_settings
from osu_coach.osu.ratelimiter import RateLimiter

REPORT_WINDOW_S = 3600.0


def visitor(request: Request) -> str:
    """Who's asking: their IP address."""
    return request.client.host if request.client else "unknown"


def report_key(who: str) -> str:
    return f"coach:reports:{who}"


async def get_redis(settings: Annotated[Settings, Depends(get_settings)]) -> AsyncIterator[Redis]:
    """Redis for the limits (it connects on first use only). Tests replace it."""
    redis = Redis.from_url(settings.redis_url)
    try:
        yield redis
    finally:
        await redis.aclose()


def get_report_limiter(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> RateLimiter | None:
    """This visitor's report limit, or None when there's no limit."""
    if settings.reports_per_hour <= 0:
        return None
    return RateLimiter(
        redis,
        limit=settings.reports_per_hour,
        window_s=REPORT_WINDOW_S,
        key=report_key(visitor(request)),
    )
