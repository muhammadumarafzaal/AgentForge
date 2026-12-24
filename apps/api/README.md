# AgentForge API

FastAPI control plane and execution worker. See the [architecture](../../docs/ARCHITECTURE.md).

```bash
uv run pytest -n 2         # needs `docker compose up -d --wait`
uv run ruff check .
uv run alembic upgrade head
```
