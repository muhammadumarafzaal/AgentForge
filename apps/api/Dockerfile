FROM ghcr.io/astral-sh/uv:0.13.9 AS uv

FROM python:3.12-slim-bookworm AS build
COPY --from=uv /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
# Same layout as the repository: settings resolve the repository root from this path.
WORKDIR /srv/apps/api
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .
RUN uv sync --frozen --no-dev

FROM python:3.12-slim-bookworm
# A new volume takes over the owner of the directory it is mounted on.
RUN useradd --system --uid 10001 agentforge \
 && install -d -o agentforge /var/lib/agentforge/documents
WORKDIR /srv/apps/api
COPY --from=build /srv /srv
ENV PATH="/srv/apps/api/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER agentforge
EXPOSE 8000
# Connections stay open longer than the web server reuses them, so none closes under a request.
# The worker and the migrations run from this image with a different command.
CMD ["uvicorn", "agentforge.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--timeout-keep-alive", "75", "--timeout-graceful-shutdown", "20"]
