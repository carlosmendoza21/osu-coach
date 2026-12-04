"""Integration tests for the production stack as it runs: through Caddy only, the way a
visitor reaches it. HTTPS and the redirect to it, the app's pages and assets with their
caching, the API under /api, upload limits, a streamed report, and what Docker publishes
(only Caddy) and refuses (Redis and Postgres without their passwords).

Run with:  uv run pytest -m integration tests/integration/test_prod_stack_live.py
Needs:     the production stack, e.g. on this machine with DOMAIN=localhost:
             docker compose -p osu-coach-prod -f docker-compose.yml \\
               -f docker-compose.prod.yml --env-file .env.prod up -d --wait
           Skips with the reason if it isn't running.
Settings:  PROD_URL (default https://localhost), PROD_PROJECT (the Compose project,
           default osu-coach-prod), PROD_CA (a CA file to trust; default: certificates
           aren't checked, as Caddy's local one for localhost isn't trusted), and
           PROD_COACH_PLAYER (a scored player's osu! id, for the streamed report).
"""

import json
import os
import shutil
import subprocess
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

pytestmark = pytest.mark.integration

URL = os.environ.get("PROD_URL", "https://localhost").rstrip("/")
PROJECT = os.environ.get("PROD_PROJECT", "osu-coach-prod")
VERIFY: str | bool = os.environ.get("PROD_CA") or False


@pytest.fixture(scope="module")
def site() -> Iterator[httpx.Client]:
    with httpx.Client(base_url=URL, verify=VERIFY, timeout=30) as client:
        try:
            client.get("/api/health")
        except httpx.HTTPError as e:
            pytest.skip(f"no production stack at {URL} ({e!r}); see this file's docstring")
        yield client


def compose(*args: str) -> subprocess.CompletedProcess[str]:
    if shutil.which("docker") is None:
        pytest.skip("docker not installed")
    return subprocess.run(["docker", "compose", "-p", PROJECT, *args], capture_output=True,
                          text=True, check=False, timeout=60)  # fmt: skip


# ---------- HTTPS ----------


def test_health_over_https(site: httpx.Client) -> None:
    r = site.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}
    assert URL.startswith("https://")


def test_http_redirects_to_https(site: httpx.Client) -> None:
    host = urlsplit(URL).hostname
    r = httpx.get(f"http://{host}/players/mrekk?x=1", follow_redirects=False)

    assert r.status_code == 308  # 308 keeps a POST a POST
    assert r.headers["location"] == f"https://{host}/players/mrekk?x=1"


# ---------- The app ----------


@pytest.mark.parametrize("path", ["/", "/players/mrekk", "/replays/1", "/replays/new",
                                  "/no/such/page"])  # fmt: skip
def test_pages_are_the_app(site: httpx.Client, path: str) -> None:
    # The app's router shows each page (its own not-found page too): the server always
    # sends index.html, and asks the browser to check it again every time.
    r = site.get(path)

    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert '<div id="root">' in r.text
    assert r.headers["cache-control"] == "no-cache"


def first_asset(site: httpx.Client) -> str:
    html = site.get("/").text
    start = html.index("/assets/")
    return html[start : html.index('"', start)]


def test_built_assets_are_cached_for_a_year(site: httpx.Client) -> None:
    r = site.get(first_asset(site))

    assert r.status_code == 200
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_a_missing_asset_is_a_404_never_cached(site: httpx.Client) -> None:
    # Edge: not index.html (it was, kept for a year, before a test found it).
    r = site.get("/assets/index-gone.js")

    assert r.status_code == 404
    assert r.headers["cache-control"] == "no-store"
    assert "<div" not in r.text


def test_public_files_are_served(site: httpx.Client) -> None:
    r = site.get("/favicon.svg")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/svg+xml")


def test_security_headers(site: httpx.Client) -> None:
    h = site.get("/").headers

    assert h["strict-transport-security"] == "max-age=31536000"
    assert h["x-content-type-options"] == "nosniff"
    assert h["x-frame-options"] == "DENY"
    assert h["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "server" not in h


def test_responses_are_compressed(site: httpx.Client) -> None:
    r = site.get(first_asset(site), headers={"accept-encoding": "gzip"})
    assert r.headers["content-encoding"] == "gzip"


# ---------- The API ----------


def test_the_api_is_under_api(site: httpx.Client) -> None:
    assert site.get("/api/nope").json() == {"detail": "Not Found"}
    assert site.get("/health").headers["content-type"].startswith("text/html")  # the app


def test_the_api_docs_work_under_api(site: httpx.Client) -> None:
    # The docs page loads the schema from the API's root path, /api.
    assert site.get("/api/docs").status_code == 200
    schema = site.get("/api/openapi.json").json()
    assert schema["servers"] == [{"url": "/api"}]
    assert "/players/{username}" in schema["paths"]


def upload(site: httpx.Client, size: int) -> httpx.Response:
    return site.post("/api/replays/upload", files={"file": ("big.osr", b"\0" * size)})


def test_a_body_over_5_mb_stops_at_caddy(site: httpx.Client) -> None:
    r = upload(site, 6_000_000)

    assert r.status_code == 413
    assert r.text.startswith("413")  # Caddy's answer: the API never saw it


def test_a_body_under_5_mb_reaches_the_api(site: httpx.Client) -> None:
    # Edge: between the two limits, the API refuses it with its own message.
    r = upload(site, 4_500_000)

    assert r.status_code == 413
    assert r.json() == {"detail": "a replay is at most 4 MB"}


def test_a_report_streams_through_caddy(site: httpx.Client) -> None:
    player = os.environ.get("PROD_COACH_PLAYER")
    if not player:
        pytest.skip("set PROD_COACH_PLAYER to a scored player's osu! id (7562902: mrekk)")
    events: list[dict[str, Any]] = []
    with site.stream("POST", f"/api/players/{player}/report",
                     headers={"accept": "text/event-stream"}, timeout=600) as r:  # fmt: skip
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        events += [json.loads(line[6:]) for line in r.iter_lines() if line.startswith("data: ")]

    assert events[-1]["type"] == "report"
    assert events[-1]["report"]["player_id"] == int(player)


def clear_report_counts() -> None:
    clear = "redis-cli --scan --pattern 'coach:reports:*' | xargs -r redis-cli del"
    r = compose("exec", "-T", "redis", "sh", "-c", clear)
    if r.returncode != 0:
        pytest.skip(f"can't reach the Compose project {PROJECT!r}'s Redis: {r.stderr.strip()}")


def test_reports_are_limited_per_visitor(site: httpx.Client) -> None:
    # Runs last of the report tests here: it uses up this machine's reports, then gives
    # them back.
    player = os.environ.get("PROD_COACH_PLAYER")
    if not player:
        pytest.skip("set PROD_COACH_PLAYER to a scored player's osu! id (7562902: mrekk)")
    clear_report_counts()
    try:
        codes = [site.post(f"/api/players/{player}/report").status_code for _ in range(6)]
        # A made-up address for the visitor: Caddy replaces it with the real one.
        spoofed = site.post(f"/api/players/{player}/report",
                            headers={"x-forwarded-for": "198.51.100.1"})  # fmt: skip
        refused = site.post(f"/api/players/{player}/report")
    finally:
        clear_report_counts()

    assert codes == [200] * 5 + [429]  # 5 an hour, unless REPORTS_PER_HOUR says otherwise
    assert spoofed.status_code == 429
    assert refused.headers["retry-after"].isdigit()
    assert refused.json()["detail"].startswith("5 reports an hour at most: try again in ")


# ---------- What Docker exposes ----------


def test_only_caddy_is_published() -> None:
    ps = compose("ps", "--format", "json")
    if ps.returncode != 0 or not ps.stdout.strip():
        pytest.skip(f"no Compose project {PROJECT!r} running here")
    containers = [json.loads(line) for line in ps.stdout.splitlines() if line.strip()]
    published = {(c["Service"], p["PublishedPort"]) for c in containers
                 for p in c.get("Publishers") or [] if p.get("PublishedPort")}  # fmt: skip

    assert {service for service, _ in published} == {"caddy"}
    assert {port for _, port in published} == {80, 443}
    assert {c["Service"] for c in containers} >= {"postgres", "redis", "api", "worker",
                                                   "sync-worker", "caddy"}  # fmt: skip


def test_redis_refuses_without_its_password() -> None:
    # No password, a wrong one, then the right one (REDISCLI_AUTH): Redis itself works.
    r = compose("exec", "-T", "redis", "sh", "-c",
                "env -u REDISCLI_AUTH redis-cli ping; redis-cli --no-auth-warning -a wrong ping;"
                " redis-cli ping")  # fmt: skip
    if r.returncode != 0 and "no such service" in r.stderr.lower():
        pytest.skip(f"no Compose project {PROJECT!r} running here")
    said = r.stdout + r.stderr

    assert "NOAUTH" in said
    assert "WRONGPASS" in said
    assert said.count("PONG") == 1


def test_postgres_refuses_the_dev_password() -> None:
    # From inside the stack's network, where the API connects from.
    script = (
        "import psycopg\n"
        "for pw in ('osu', 'wrong'):\n"
        "    try:\n"
        "        psycopg.connect(f'postgresql://osu:{pw}@postgres:5432/osu_coach')\n"
        "        print(pw, 'connected')\n"
        "    except psycopg.OperationalError:\n"
        "        print(pw, 'refused')\n"
    )
    r = compose("exec", "-T", "api", "python", "-c", script)
    if r.returncode != 0 and "no such service" in r.stderr.lower():
        pytest.skip(f"no Compose project {PROJECT!r} running here")

    assert r.stdout.split() == ["osu", "refused", "wrong", "refused"]
