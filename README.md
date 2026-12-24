# AgentForge

A multi-tenant platform for building, running, evaluating and deploying AI agents.

> **Status: early development.** [PROJECT_STATUS.md](PROJECT_STATUS.md) lists what works today,
> and [ROADMAP.md](ROADMAP.md) lists what is planned.

## Stack

| Layer | Technology |
| --- | --- |
| Web | Next.js (App Router), TypeScript, Tailwind CSS, TanStack Query |
| API | FastAPI, Pydantic, SQLAlchemy, Alembic |
| Execution | arq workers, LangGraph |
| Data | PostgreSQL with pgvector and row-level security, Redis |

## Quick start

Requirements: Docker, Python 3.12, [uv](https://docs.astral.sh/uv/), Node.js 22.

```bash
python scripts/bootstrap_env.py        # writes .env with generated secrets
docker compose up -d --wait            # PostgreSQL and Redis

cd apps/api
uv sync
uv run alembic upgrade head
uv run uvicorn agentforge.main:app --port 8000
uv run arq agentforge.worker.WorkerSettings   # in a second terminal

cd ../web
npm ci
npm run dev                            # http://localhost:3000
```

No model provider key is needed to try it: the built-in **mock** provider returns clearly labelled
canned output.

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Project status](PROJECT_STATUS.md)
- [Roadmap](ROADMAP.md)
