# Architecture

AgentForge is a modular monolith with a separately scalable execution worker. Both processes run the
same Python package and share one PostgreSQL database.

```mermaid
flowchart LR
  B[Browser] -->|same origin| W[Next.js web]
  W -->|/api/v1 proxy| A[FastAPI control plane]
  A -->|SQL, app role, RLS| P[(PostgreSQL + pgvector)]
  A -->|enqueue run id| R[(Redis)]
  R -->|job| X[Execution worker]
  X -->|LangGraph run| G[Model gateway]
  G --> L[OpenAI / Anthropic / Gemini / OpenRouter / Groq / Ollama / mock]
  X -->|tools| M[MCP servers]
  X -->|run, traces, usage| P
  A -->|uploads| S[(Document storage)]
  S --> X
  X -->|run events| R
  R -->|SSE| A
```

## Control plane and execution plane

The **control plane** (`agentforge.main`) handles identity, tenancy, configuration and reads. It never
calls a model provider during a run. It validates a request, writes a `queued` run, enqueues the run
id and returns.

The **execution plane** (`agentforge.worker`) loads the run and its immutable agent version, executes
it with LangGraph, and publishes events to a Redis stream. The API relays that stream to the browser
over Server-Sent Events, so a dropped connection resumes from the last event id and never affects the
run itself.

## Tenant isolation

Isolation has two independent layers.

1. **Application authorization.** Every request resolves an organization membership and a role. Each
   endpoint declares the permission it needs.
2. **Row-level security.** The API and worker connect as `agentforge_app`, which owns no tables and
   cannot bypass RLS. Each transaction sets `app.org_id` and `app.user_id`; policies compare them with
   the row. With no organization set, a query on a tenant table returns no rows.

A missing `WHERE` clause therefore fails closed. Composite foreign keys that include
`organization_id` stop a row in one tenant from referencing a row in another.

## Tools

Every kind of tool is a source in `execution/toolbox.py` that turns an agent version into callable tools for one
run. The model only names a tool. Whether it runs is decided by code at the time of the call.

MCP servers are contacted only by the worker, for discovery, trial calls and runs. The API stores a request and
the browser polls for the result, so a slow server never holds an API connection. A server that fails
repeatedly is paused for a short time.

## Workflows

A workflow is a graph of typed steps, stored as an immutable version. The server validates it when it is saved and
again when it runs: every connection, reference, loop limit and parallel section, and that its agents, models, tools
and knowledge bases exist in the project. `workflows/compiler.py` turns it into a LangGraph graph. Each step type is
one handler in `workflows/nodes`.

- Every attempt of a step is stored with its input, output and duration.
- The state is saved after each step, encrypted. A run continues from there after a failure, a restart or a pause.
- A worker holds a lease on the run it executes. If the worker disappears, another one takes over once the lease has
  run out. A step that could have had an effect is not repeated without a person's consent.

## Approvals

A tool call or a workflow step that needs an approval ends the job. The run is stored as `waiting_approval` and takes
no worker. The request keeps a digest of the exact action. When someone decides, a new job continues the run and
compares the digest again right before the action, so a changed tool or argument is never run on an old approval.

## Knowledge and memory

The API stores an uploaded file and queues it. The worker reads it in a separate process with limits on time and
size, splits it into passages, embeds them and stores them with their vectors in PostgreSQL. A search ranks by
meaning and by words, combines both rankings, and covers only documents that the person behind the run may read.

Conversations send earlier turns again, up to a token budget. Long-term memory is a set of short facts per person,
agent or project, kept only by agents that have it turned on.

## Evaluation

An experiment runs in the worker in short stretches, so it does not keep other work waiting, and holds a lease like a
workflow run. Each example is a normal agent run that acts for the person who started the experiment. Evaluators are
rules, comparisons of vectors, or a judge: a model that rates an answer on one criterion and returns JSON. A judgement
that is missing or invalid is recorded as missing and never replaced by a default score.

## Built-in assistants

Six assistants answer questions about the organization: a supervisor that hands over to five specialists. Their
prompts and tools are versioned in `assistants/`, and a run records the versions it used. They share the model loop,
the metering and the limits with agents. Their conversations have tables of their own, because they are private to one
person. The tools call the same functions as the API with the rights of that person. A change is stored as a proposal
and made by the API when the person confirms it.

## Deployments and usage

A deployment points to its latest revision, and a revision to one immutable version of an agent or a workflow. A rollback is a new revision. An
API key is resolved before the tenant is known, through a function in the database that returns only that key. After
that the same row-level security applies as for people.

Every new run, from a person, a key or a workflow, passes one check under a lock on the organization, so requests at
the same moment cannot pass a limit together. Usage is counted per day in the transaction that stores a run or a model
call, so it matches what was recorded.

A webhook delivery is stored in the transaction that ends the run or asks for an approval. The worker sends it at once and a periodic job
sends whatever is due, so an event is not lost when Redis or a worker fails.

## Observability

A trace is built from what a run recorded anyway: its steps, model calls, tool calls, searches and approvals. Only
operations that leave no other record are stored as spans. So a trace cannot disagree with the run, and the same rules
decide who may see it. The analytics leave out the runs of experiments, while the usage page counts them.

An owner can set a time after which finished runs are deleted. It is off by default and does not touch experiments.
Finished traces can also be sent to a collector, and the API can offer counters for Prometheus. Both are for the operator
and contain no input or output.

## Lost work

The database is the record of what has to be done, and the queue in Redis only a way to do it soon. Every five minutes the
worker looks for runs, experiments, documents and decisions that should have moved on and have not, and queues them
again. A job checks what is left to do before it starts, so a second one does no harm.

## Decisions

| Decision | Reason |
| --- | --- |
| Own provider adapters, not LiteLLM | A few providers are in scope. Thin adapters keep capability differences explicit and keep credentials out of a third-party layer's logging. Anthropic goes through its official SDK, the others through `httpx`. |
| arq on Redis for jobs | Redis is already required for streaming and rate limits. Run state lives in PostgreSQL, so the queue can be replaced. |
| Agent versions are append-only | Runs, evaluations and deployments must refer to configuration that cannot change. The application role has no UPDATE or DELETE privilege on them. |
| Cookie sessions through a same-origin proxy | Tokens stay in `httpOnly` cookies, out of reach of scripts, and no CORS setup is needed. |
| Vector search is exact | The access rule is applied before ranking. An approximate index would pick candidates first and could miss passages the person may read. Knowledge bases have a size limit in return. |
| Mock provider is a separate provider type | Mock output is stored and shown as mock. It is never a silent fallback for a real provider. |
