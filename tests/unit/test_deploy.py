"""Unit tests for the production stack's files: docker-compose.prod.yml on top of
docker-compose.yml, the Caddyfile, the frontend's Dockerfile and .env.prod.example. They
read the files only (no Docker): what faces the internet, which secrets are required, and
that the parts agree with each other (the /api prefix, the served folder, the settings).

tests/integration/test_prod_stack_live.py checks a running production stack.
"""

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "docker-compose.yml"
PROD = ROOT / "docker-compose.prod.yml"
CADDYFILE = ROOT / "frontend" / "Caddyfile"
FRONTEND_DOCKERFILE = ROOT / "frontend" / "Dockerfile"
ENV_EXAMPLE = ROOT / ".env.prod.example"
VITE_CONFIG = ROOT / "frontend" / "vite.config.ts"

APP_SERVICES = ["migrate", "api", "worker", "sync-worker"]  # run the Python image


class Reset(list[Any]):
    """Compose's `!reset` tag: the value replaces the base file's instead of adding to it."""


class ComposeLoader(yaml.SafeLoader):
    pass


ComposeLoader.add_constructor(
    "!reset",
    lambda loader, node: Reset(loader.construct_sequence(node)),  # type: ignore[arg-type]
)


def load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.load(path.read_text(encoding="utf-8"), Loader=ComposeLoader)
    return data


@pytest.fixture(scope="module")
def base() -> dict[str, Any]:
    return load(BASE)["services"]  # type: ignore[no-any-return]


@pytest.fixture(scope="module")
def prod() -> dict[str, Any]:
    return load(PROD)["services"]  # type: ignore[no-any-return]


def published(service: str, base: dict[str, Any], prod: dict[str, Any]) -> list[str]:
    """The ports a service publishes with both files: production's replace the base's
    when reset, and add to them otherwise (as Compose merges lists)."""
    b = base.get(service, {}).get("ports", [])
    p = prod.get(service, {}).get("ports")
    if p is None:
        return list(b)
    return list(p) if isinstance(p, Reset) else [*b, *p]


def env_vars(text: str) -> dict[str, str]:
    """Each ${VAR...} a file reads, with what follows its name (":?message", ":-default")."""
    return {m[1]: m[2] for m in re.finditer(r"\$\{(\w+)([^}]*)\}", text)}


# ---------- What faces the internet ----------


def test_only_caddy_publishes_ports(base: dict[str, Any], prod: dict[str, Any]) -> None:
    services = set(base) | set(prod)
    publishing = {s for s in services if published(s, base, prod)}

    assert publishing == {"caddy"}


def test_caddy_publishes_http_and_https(base: dict[str, Any], prod: dict[str, Any]) -> None:
    # 80 for Let's Encrypt's check and the redirect to HTTPS; 443/udp for HTTP/3.
    assert sorted(published("caddy", base, prod)) == ["443:443", "443:443/udp", "80:80"]


@pytest.mark.parametrize("service", ["postgres", "redis", "api"])
def test_the_dev_ports_are_reset_not_added_to(service: str, prod: dict[str, Any]) -> None:
    # Edge: `ports: []` without !reset adds nothing to the base's list, so the dev ports
    # (5432, 6379, 8000 with dev passwords) would still be published.
    assert isinstance(prod[service]["ports"], Reset)
    assert prod[service]["ports"] == []


def test_the_api_trusts_forwarded_headers_only_behind_caddy(
    base: dict[str, Any], prod: dict[str, Any]
) -> None:
    # --forwarded-allow-ips * believes any sender's X-Forwarded-For: safe only when the
    # API can't be reached except through Caddy.
    command = prod["api"]["command"]
    assert command[command.index("--forwarded-allow-ips") + 1] == "*"
    assert "--proxy-headers" in command
    assert published("api", base, prod) == []


# ---------- Secrets ----------


@pytest.mark.parametrize(
    ("variable", "where"),
    [
        ("POSTGRES_PASSWORD", "postgres"),
        ("REDIS_PASSWORD", "redis"),
        ("OSU_CLIENT_ID", "api"),
        ("OSU_CLIENT_SECRET", "api"),
        ("DOMAIN", "caddy"),
    ],
)
def test_required_settings_stop_the_stack_when_missing(variable: str, where: str) -> None:
    # `${VAR:?message}`: Compose refuses to start without it, rather than starting with
    # an empty password.
    text = PROD.read_text(encoding="utf-8")
    uses = re.findall(rf"\$\{{{variable}([^}}]*)\}}", text)

    assert uses, f"{variable} not used"
    assert all(u.startswith(":?") for u in uses), f"{variable} has a default: {uses}"


def test_no_dev_password_in_production(prod: dict[str, Any]) -> None:
    for s in APP_SERVICES:
        env = prod[s]["environment"]
        assert "osu:osu@" not in env["DATABASE_URL"]
        assert "${POSTGRES_PASSWORD:?" in env["DATABASE_URL"]
        assert env["REDIS_URL"].startswith("redis://:${REDIS_PASSWORD:?")


def test_redis_requires_its_password(prod: dict[str, Any]) -> None:
    redis = prod["redis"]
    assert "--requirepass" in " ".join(redis["command"])
    # The health check's redis-cli logs in with REDISCLI_AUTH: the same password.
    assert redis["environment"]["REDISCLI_AUTH"] == redis["environment"]["REDIS_PASSWORD"]


def test_postgres_gets_the_password_the_app_uses(prod: dict[str, Any]) -> None:
    password = prod["postgres"]["environment"]["POSTGRES_PASSWORD"]
    assert password.startswith("${POSTGRES_PASSWORD:?")
    assert all("${POSTGRES_PASSWORD" in prod[s]["environment"]["DATABASE_URL"]
               for s in APP_SERVICES)  # fmt: skip


# ---------- Settings ----------


@pytest.mark.parametrize("service", APP_SERVICES)
def test_every_dev_setting_is_set_in_production(
    service: str, base: dict[str, Any], prod: dict[str, Any]
) -> None:
    # A setting added to the dev stack and forgotten here would silently fall back to the
    # app's default (localhost URLs) in production.
    assert set(base[service]["environment"]) <= set(prod[service]["environment"])
    assert prod[service]["environment"]["ENV"] == "prod"


@pytest.mark.parametrize("service", APP_SERVICES)
def test_production_limits_reports(service: str, prod: dict[str, Any]) -> None:
    # Development has no limit (the setting's default is 0); production 5 an hour unless
    # .env.prod says otherwise.
    assert prod[service]["environment"]["REPORTS_PER_HOUR"] == "${REPORTS_PER_HOUR:-5}"
    assert "REPORTS_PER_HOUR=" in ENV_EXAMPLE.read_text(encoding="utf-8")


def test_the_example_lists_every_required_setting() -> None:
    required = {v for v, rest in env_vars(PROD.read_text(encoding="utf-8")).items()
                if rest.startswith(":?")}  # fmt: skip
    listed = {line.split("=")[0] for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
              if line and not line.startswith("#")}  # fmt: skip

    assert required <= listed
    assert required == {"DOMAIN", "POSTGRES_PASSWORD", "REDIS_PASSWORD", "OSU_CLIENT_ID",
                        "OSU_CLIENT_SECRET"}  # fmt: skip


def test_the_example_has_no_values() -> None:
    # It's committed: a value here would be a secret on GitHub.
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            assert line.endswith("="), line


def test_the_real_env_file_is_ignored_by_git() -> None:
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    ignored = subprocess.run(["git", "check-ignore", "-q", ".env.prod"], cwd=ROOT, check=False)
    tracked = subprocess.run(["git", "check-ignore", "-q", ".env.prod.example"], cwd=ROOT,
                             check=False)  # fmt: skip

    assert ignored.returncode == 0
    assert tracked.returncode == 1  # edge: the example must not be ignored with it


# ---------- Restarts ----------


@pytest.mark.parametrize("service", ["postgres", "redis", "api", "worker", "sync-worker", "caddy"])
def test_long_running_services_restart(service: str, prod: dict[str, Any]) -> None:
    assert prod[service]["restart"] == "unless-stopped"


def test_migrate_runs_once(prod: dict[str, Any]) -> None:
    # Edge: it exits when done; a restart policy would run the migrations again and again.
    assert "restart" not in prod["migrate"]


# ---------- The parts agree ----------


def caddyfile() -> str:
    return CADDYFILE.read_text(encoding="utf-8")


def test_caddy_passes_api_to_the_api_without_the_prefix(prod: dict[str, Any]) -> None:
    text = caddyfile()
    # handle_path strips /api, as Vite's proxy does in development.
    assert re.search(r"handle_path /api/\* \{[^}]*\{[^}]*\}\s*reverse_proxy api:8000", text)
    assert "rewrite: (path) => path.replace(/^\\/api/, '')" in VITE_CONFIG.read_text(
        encoding="utf-8"
    )
    command = prod["api"]["command"]
    assert command[command.index("--root-path") + 1] == "/api"  # the docs' links
    assert "8000" in command


def test_caddy_serves_the_built_app() -> None:
    dockerfile = FRONTEND_DOCKERFILE.read_text(encoding="utf-8")
    assert "COPY --from=build /app/dist /srv" in dockerfile
    assert "COPY Caddyfile /etc/caddy/Caddyfile" in dockerfile
    assert caddyfile().count("root * /srv") == 2


def test_pages_fall_back_to_the_app_but_assets_dont() -> None:
    text = caddyfile()
    assets = text[text.index("handle /assets/*") : text.index("handle {")]
    pages = text[text.index("handle {") : text.index("handle_errors")]

    assert "try_files" not in assets  # a missing asset is a 404, not index.html
    assert "immutable" in assets
    assert "try_files {path} /index.html" in pages
    assert 'Cache-Control "no-cache"' in pages


def test_errors_are_never_cached() -> None:
    text = caddyfile()
    errors = text[text.index("handle_errors") :]
    assert 'Cache-Control "no-store"' in errors.split("}")[0]


def test_the_upload_limit_is_above_the_apis() -> None:
    # Caddy's limit must let every replay the API accepts (16 MB) through.
    from osu_coach.api.replays import MAX_UPLOAD_BYTES

    size = re.search(r"max_size (\d+)MB", caddyfile())
    assert size
    assert int(size[1]) * 1_000_000 > MAX_UPLOAD_BYTES


def test_the_site_is_the_domain_setting() -> None:
    assert caddyfile().count("{$DOMAIN") == 1
