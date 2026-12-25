from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Response
from sqlalchemy import text

from agentforge.api.middleware import RequestContextMiddleware
from agentforge.api.routes import (
    agents,
    api_keys,
    approvals,
    assistant,
    auth,
    datasets,
    deployments,
    evaluators,
    experiments,
    invoke,
    knowledge,
    mcp,
    memories,
    metrics,
    observability,
    organization_data,
    organizations,
    overview,
    projects,
    providers,
    runs,
    threads,
    usage,
    webhooks,
    workflow_runs,
    workflows,
    workspaces,
)
from agentforge.core.config import get_settings
from agentforge.core.db import get_engine
from agentforge.core.errors import install_error_handlers
from agentforge.core.logging import configure_logging
from agentforge.core.redis import get_redis
from agentforge.execution.queue import get_queue


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    yield
    await get_engine().dispose()
    await get_redis().aclose()
    await get_queue().aclose()


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(json=settings.environment == "production")
    app = FastAPI(
        title="AgentForge API",
        version="0.1.0",
        openapi_url="/api/v1/openapi.json",
        docs_url="/api/v1/docs",
        redoc_url=None,
        lifespan=lifespan,
    )
    app.add_middleware(RequestContextMiddleware)
    install_error_handlers(app)

    api = APIRouter(prefix="/api/v1")
    for module in (
        auth,
        organizations,
        organization_data,
        workspaces,
        projects,
        providers,
        agents,
        runs,
        overview,
        mcp,
        deployments,
        invoke,
        api_keys,
        webhooks,
        usage,
        workflows,
        workflow_runs,
        approvals,
        knowledge,
        memories,
        threads,
        observability,
        datasets,
        evaluators,
        experiments,
        assistant,
    ):
        api.include_router(module.router)
    app.include_router(api)
    app.include_router(metrics.router)

    @app.get("/healthz", tags=["health"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", tags=["health"])
    async def readyz(response: Response) -> dict[str, str]:
        checks = {"database": "ok", "redis": "ok"}
        try:
            async with get_engine().connect() as connection:
                await connection.execute(text("SELECT 1"))
        except Exception:
            checks["database"] = "unavailable"
        try:
            await get_redis().ping()
        except Exception:
            checks["redis"] = "unavailable"
        if "unavailable" in checks.values():
            response.status_code = 503
        return checks

    return app


app = create_app()
