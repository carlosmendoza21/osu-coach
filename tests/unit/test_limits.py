"""Unit tests for the report limit (osu_coach.api.limits) and the message a refused
visitor gets (osu_coach.api.coach.too_many). The limit's counting is the osu! rate
limiter's (tests/unit/test_ratelimiter.py); the endpoint with the limit is tested over
Postgres in tests/integration/test_coach_live.py, and through Caddy in
tests/integration/test_prod_stack_live.py.
"""

import pytest
from fakeredis import FakeAsyncRedis
from starlette.requests import Request

from osu_coach.api.coach import too_many
from osu_coach.api.limits import REPORT_WINDOW_S, get_report_limiter, report_key, visitor
from osu_coach.config import Settings


def request(client: tuple[str, int] | None = ("203.0.113.7", 50000)) -> Request:
    return Request({"type": "http", "method": "POST", "path": "/", "headers": [],
                    "client": client})  # fmt: skip


@pytest.mark.parametrize(
    ("limit", "wait_s", "text"),
    [
        (5, 3600.0, "5 reports an hour at most: try again in 60 minutes"),
        (5, 61.0, "5 reports an hour at most: try again in 2 minutes"),  # rounded up
        (5, 60.0, "5 reports an hour at most: try again in 1 minute"),  # edge: one, not "1 minutes"
        (5, 0.001, "5 reports an hour at most: try again in 1 minute"),  # edge: never "0 minutes"
        (1, 120.0, "1 report an hour at most: try again in 2 minutes"),  # edge: one report
    ],
)
def test_too_many(limit: int, wait_s: float, text: str) -> None:
    assert too_many(limit, wait_s) == text


def test_a_visitor_is_their_address() -> None:
    assert visitor(request()) == "203.0.113.7"
    assert visitor(request(("2001:db8::1", 1))) == "2001:db8::1"  # IPv6 as it is


def test_no_address_is_one_visitor() -> None:
    # Edge: no client (some test transports): counted together, not let through.
    assert visitor(request(None)) == "unknown"


def test_each_visitor_has_their_own_key() -> None:
    assert report_key("203.0.113.7") == "coach:reports:203.0.113.7"
    assert report_key("a") != report_key("b")


@pytest.mark.parametrize("per_hour", [0, -1])  # edge: 0 is off; a negative too
def test_no_limit(per_hour: int) -> None:
    settings = Settings(reports_per_hour=per_hour)

    assert get_report_limiter(request(), settings, FakeAsyncRedis()) is None


def test_the_limit_for_this_visitor() -> None:
    redis = FakeAsyncRedis()
    limiter = get_report_limiter(request(), Settings(reports_per_hour=5), redis)

    assert limiter is not None
    assert (limiter.limit, limiter.window_s) == (5, REPORT_WINDOW_S)
    assert limiter.key == "coach:reports:203.0.113.7"
    assert limiter.redis is redis


async def test_visitors_are_counted_apart() -> None:
    redis = FakeAsyncRedis()
    settings = Settings(reports_per_hour=1)
    one = get_report_limiter(request(("203.0.113.7", 1)), settings, redis)
    other = get_report_limiter(request(("203.0.113.8", 1)), settings, redis)
    again = get_report_limiter(request(("203.0.113.7", 2)), settings, redis)  # another port
    assert one and other and again

    assert await one.try_acquire() == 0
    assert await other.try_acquire() == 0  # their own hour
    assert await again.try_acquire() > 0  # the same visitor, whatever the port


def test_development_has_no_limit() -> None:
    assert Settings.model_fields["reports_per_hour"].default == 0
