# Deployment guide

AgentForge runs as three processes from two images, next to PostgreSQL and Redis.

| Process | Image | Command | Scale |
| --- | --- | --- | --- |
| Web | `agentforge-web` | default | by traffic |
| API | `agentforge-api` | default | by traffic |
| Worker | `agentforge-api` | `arq agentforge.worker.WorkerSettings` | by concurrent runs, 10 per worker |

## On one machine

```bash
python scripts/bootstrap_env.py
docker compose --profile app up -d --build --wait
```

The application is at http://localhost:3000. Set `WEB_PORT` in `.env` if that port is taken. PostgreSQL and
Redis are bound to `127.0.0.1` and the API is not published at all: the web container forwards to it.

## In production

1. **PostgreSQL 16** with the `vector` and `pg_trgm` extensions. Create the application role as
   [01-app-role.sh](../infra/postgres/01-app-role.sh) does. It must not own tables, be a superuser or have
   `BYPASSRLS`: tenant isolation depends on that.
2. **Redis 7** with persistence. It holds the job queue, the live event streams and the rate limits. Finished
   runs are in PostgreSQL.
3. **Migrations.** Run `alembic upgrade head` once per release, before the new API and worker start. Only this
   step gets `POSTGRES_OWNER_PASSWORD`.
4. **Settings.** Set `ENVIRONMENT=production`, which turns on `Secure` cookies and JSON logs, and set
   `WEB_ORIGIN` to the public address. Inject secrets from a secret manager and not from a file in the image.
5. **TLS** ends at your load balancer or ingress. The web server does not compress responses, because that
   would buffer event streams. Compress at the edge and exclude `text/event-stream`.
6. **Client addresses.** Rate limits use the visitor's address from `X-Forwarded-For`. Set
   `FORWARDED_ALLOW_IPS` on the API to the addresses of your own proxies only. If it is too narrow, all
   visitors share one limit. If it is too wide, a visitor can fake their address.
7. **MCP servers.** Leave `MCP_ALLOWED_HOSTS` empty unless a trusted server runs on your private network. Every
   organization can use every entry of `MCP_STDIO_SERVERS`, and the worker starts those programs itself, so
   list only programs that are safe to share. Do not run the demo server in production.
8. **Documents.** The API and the worker need the same storage. Compose shares a volume. On several machines, set
   `STORAGE_BACKEND=s3` and the `S3_*` settings for any S3-compatible service. S3 is tested against a local
   stand-in only, not against a real service.
9. **Webhooks.** Leave `WEBHOOK_ALLOWED_HOSTS` empty unless a trusted receiver runs on your private network. The worker
   needs outbound `https` access.
10. **Plans.** The default plan has no limits. Before you let other people sign up, set some with
    `python scripts/plans.py`, which also assigns plans to organizations.
11. **Web image.** The API address is fixed when the image is built:
    `docker build --build-arg API_INTERNAL_URL=http://api.internal:8000 apps/web`.

## Health

- `GET /healthz`: the process is alive.
- `GET /readyz`: PostgreSQL and Redis are reachable. It returns 503 when one is not.

The worker has no HTTP endpoint and exits when it loses Redis, so run it with a restart policy.

## Monitoring

Both are off by default.

- `METRICS_TOKEN` turns on `GET /metrics` of the API in the format of Prometheus, for requests with that token.
- `OTLP_TRACES_ENDPOINT` sends the finished traces of all organizations to a collector that accepts OTLP over HTTP with
  JSON: names, times, tokens, cost and error codes, never input, output or error messages. `OTLP_HEADERS` can carry a
  key. This was tested against a local stand-in only, not against LangSmith or another service.

## Backups

Back up PostgreSQL, the document storage and `CREDENTIAL_ENCRYPTION_KEY`, the key separately from the rest. Without
the key, every stored credential and every waiting run is unreadable.

For the Compose installation there are two scripts. CI runs both on every change and compares the result.

```bash
scripts/backup.sh backups/2026-12-25     # the application can keep running
scripts/restore.sh backups/2026-12-25    # into a new installation with an empty database
docker compose --profile app up -d --wait
```

Elsewhere, use `pg_dump -Fc` as the role that owns the tables, because the application role sees only one organization at
a time. The application role has to exist before `pg_restore`. Save the documents after the database: a file too many
does no harm, a missing one does. Redis needs no backup:
work that was queued is found in the database and queued again within half an hour.

The data of a deleted organization remains in older backups, so do not keep them longer than you promise your users.

## Stopping and upgrading

The worker finishes or fails its current agent runs when it receives `SIGTERM`, and hands workflow runs over. Give it at
least 30 seconds. An agent run whose worker disappears is marked failed with the code `worker_lost` and is not repeated,
because its tools may already have had an effect. A workflow run continues from its last step within about seven minutes, or
as soon as someone resumes it.

## Not provided

There are no Kubernetes manifests or cloud templates. The images have only been run with Docker Compose.
