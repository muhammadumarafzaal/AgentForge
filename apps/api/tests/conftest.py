"""Test harness.

Each pytest-xdist worker gets its own database and Redis index, so suites run in parallel without
sharing state. Checkouts that run their tests at the same time also need different TEST_SLOT values
(0 to 6). The database is created and migrated by the owner role; the application under test
connects as the restricted role, exactly as in production.
"""

import asyncio
import hashlib
import os
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import pytest
from dotenv import dotenv_values

API_ROOT = Path(__file__).resolve().parent.parent
WORKER = os.environ.get("PYTEST_XDIST_WORKER", "main")
SLOT = int(os.environ.get("TEST_SLOT", "0"))
WORKER_INDEX = int(WORKER.removeprefix("gw")) if WORKER.startswith("gw") else 0

for key, value in dotenv_values(API_ROOT.parent.parent / ".env").items():
    if value is not None:
        os.environ.setdefault(key, value)
os.environ["ENVIRONMENT"] = "test"
os.environ["SMTP_HOST"] = ""
os.environ["OLLAMA_ALLOWED_HOSTS"] = "localhost:11434"
os.environ["STORAGE_BACKEND"] = "local"
os.environ["STORAGE_DIR"] = tempfile.mkdtemp(prefix="agentforge-test-")
os.environ["POSTGRES_DB"] = f"agentforge_test_{SLOT}_{WORKER}"
REDIS_INDEX = 8 + SLOT * 8 + WORKER_INDEX
os.environ["REDIS_URL"] = os.environ["REDIS_URL"].rsplit("/", 1)[0] + f"/{REDIS_INDEX}"

import httpx  # noqa: E402
from argon2 import PasswordHasher  # noqa: E402

from agentforge.core import security  # noqa: E402
from agentforge.core.config import get_settings  # noqa: E402
from agentforge.core.db import get_engine  # noqa: E402
from agentforge.core.redis import get_redis  # noqa: E402
from agentforge.execution.queue import get_queue  # noqa: E402
from agentforge.main import create_app  # noqa: E402

PASSWORD = "correct-horse-battery"

# Same algorithm with a minimal work factor: the default cost dominates test time.
security._hasher = PasswordHasher(time_cost=1, memory_cost=64, parallelism=1)


def _connect(database: str):
    settings = get_settings()
    return asyncpg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_owner_user,
        password=settings.postgres_owner_password.get_secret_value(),
        database=database,
    )


def _template_name() -> str:
    """Name the template after the migrations, so any change to them builds a new one."""
    digest = hashlib.sha256()
    sources = [*(API_ROOT / "migrations").rglob("*.py"), API_ROOT / "src/agentforge/core/rls.py"]
    for path in sorted(sources):
        digest.update(path.read_bytes())
    return f"agentforge_template_{digest.hexdigest()[:12]}"


async def _create_database() -> None:
    """Migrate one template per schema version, then clone it, which takes milliseconds."""
    template = _template_name()
    target = get_settings().postgres_db
    admin = await _connect("postgres")
    try:
        # One worker builds the template while the others wait here.
        await admin.execute("SELECT pg_advisory_lock(727274)")
        ready = await admin.fetchval(
            "SELECT datistemplate FROM pg_database WHERE datname = $1", template
        )
        if not ready:
            await admin.execute(f'DROP DATABASE IF EXISTS "{template}" WITH (FORCE)')
            await admin.execute(f'CREATE DATABASE "{template}"')
            connection = await _connect(template)
            await connection.execute("CREATE EXTENSION vector; CREATE EXTENSION pg_trgm;")
            await connection.close()
            subprocess.run(  # noqa: ASYNC221
                [sys.executable, "-m", "alembic", "upgrade", "head"],
                cwd=API_ROOT,
                env=os.environ | {"POSTGRES_DB": template},
                check=True,
            )
            await admin.execute(f'ALTER DATABASE "{template}" IS_TEMPLATE true')
        await admin.execute(f'DROP DATABASE IF EXISTS "{target}" WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE "{target}" TEMPLATE "{template}"')
        # Test data does not need to survive a crash, so commits skip the disk flush.
        await admin.execute(f'ALTER DATABASE "{target}" SET synchronous_commit = off')
    finally:
        await admin.close()


async def owner_connection() -> asyncpg.Connection:
    return await asyncpg.connect(get_settings().owner_dsn.replace("+asyncpg", ""))


@pytest.fixture(scope="session", autouse=True)
def database() -> None:
    asyncio.run(_create_database())


@pytest.fixture(scope="session", autouse=True)
async def _connections(database: None) -> AsyncIterator[None]:
    await get_redis().flushdb()
    yield
    await get_engine().dispose()
    await get_redis().aclose()
    await get_queue().aclose()


@pytest.fixture(autouse=True)
async def _clean_redis(_connections: None) -> None:
    """Forget rate limits and queued jobs, which may be due only in days."""
    redis = get_redis()
    keys = [key async for key in redis.scan_iter("ratelimit:*")]
    await redis.delete("arq:queue", *keys)


@pytest.fixture(scope="session")
def app():
    return create_app()


def make_client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test/api/v1",
        headers={"X-AgentForge-Client": "tests"},
    )


@dataclass
class Account:
    client: httpx.AsyncClient
    user_id: UUID
    org_id: UUID
    email: str


@pytest.fixture
async def signup(app) -> AsyncIterator[Callable[..., Awaitable[Account]]]:
    clients: list[httpx.AsyncClient] = []

    async def _signup(name: str = "Ada") -> Account:
        client = make_client(app)
        clients.append(client)
        email = f"{uuid4().hex[:12]}@example.com"
        response = await client.post(
            "/auth/register", json={"email": email, "name": name, "password": PASSWORD}
        )
        assert response.status_code == 201, response.text
        body = response.json()
        org_id = body["memberships"][0]["organization_id"]
        client.headers["X-Organization-Id"] = org_id
        return Account(client, UUID(body["user"]["id"]), UUID(org_id), email)

    yield _signup
    for client in clients:
        await client.aclose()


@pytest.fixture
async def owner(signup) -> Account:
    return await signup("Owner")


@pytest.fixture
def join(signup):
    """Add a new user to an existing organization with the given role."""

    async def _join(host: Account, role: str) -> Account:
        guest = await signup(role)
        created = await host.client.post(
            "/organizations/current/invitations", json={"email": guest.email, "role": role}
        )
        assert created.status_code == 201, created.text
        token = created.json()["accept_url"].split("#")[1]
        accepted = await guest.client.post(
            "/organizations/invitations/accept", json={"token": token}
        )
        assert accepted.status_code == 200, accepted.text
        guest.client.headers["X-Organization-Id"] = str(host.org_id)
        return Account(guest.client, guest.user_id, host.org_id, guest.email)

    return _join


async def default_workspace(account: Account) -> str:
    return (await account.client.get("/workspaces")).json()[0]["id"]


async def create_project(account: Account, name: str = "Support") -> dict:
    response = await account.client.post(
        "/projects", json={"workspace_id": await default_workspace(account), "name": name}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def create_provider(account: Account, kind: str = "mock", **fields) -> dict:
    response = await account.client.post("/providers", json={"name": kind, "kind": kind} | fields)
    assert response.status_code == 201, response.text
    return response.json()


async def create_agent(account: Account, name: str = "Helper", **config) -> tuple[dict, dict]:
    """Create an agent on the mock provider, reusing the project and provider if they exist."""
    projects = (await account.client.get("/projects")).json()["items"]
    project = projects[0] if projects else await create_project(account)
    if "model" not in config:
        existing = [
            p for p in (await account.client.get("/providers")).json() if p["kind"] == "mock"
        ]
        provider = existing[0] if existing else await create_provider(account)
        config["model"] = {"primary": {"provider_id": provider["id"], "model": "mock-1"}}
    config = {"system_prompt": "Be helpful.", "retry": {"backoff_seconds": 0}} | config
    response = await account.client.post(
        "/agents", json={"project_id": project["id"], "name": name, "config": config}
    )
    assert response.status_code == 201, response.text
    return response.json(), config
