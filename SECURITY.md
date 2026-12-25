# Security

## Reporting a vulnerability

Report it privately through **Security → Report a vulnerability** on the GitHub repository. Please do
not open a public issue. Include the affected endpoint or file, the steps to reproduce, and what an
attacker gains.

AgentForge is in early development and has not had an independent security review.

## Tenant isolation

| Layer | What it does |
| --- | --- |
| Authorization | Every request resolves one organization membership and its role. Each endpoint declares the permission it needs. A resource the caller may not see returns 404. |
| Row-level security | The API and worker use a database role that owns no tables, is not a superuser and cannot bypass RLS. Policies compare each row with the organization set for the transaction. With none set, tenant tables return nothing. |
| Foreign keys | References between tenant tables include `organization_id`, so a row can never point into another tenant. |

Two tables have no row-level security, because they are read before the caller is known: `users` and
`auth_sessions`.

## Sessions

- Passwords are hashed with Argon2id. A login for an unknown address takes as long as a wrong password.
- The access token lives 15 minutes in an `httpOnly`, `SameSite=Lax` cookie, `Secure` in production. The
  session behind it is checked on every request, so signing out takes effect immediately.
- The refresh token rotates on every use and only its hash is stored. Presenting a token that was already
  replaced revokes the whole session.
- Requests that change data need the `X-AgentForge-Client` header, which a cross-site form cannot send.
- A password reset link is signed, lasts 30 minutes and works once, because it is tied to the current password
  hash. The answer to a reset request never reveals whether the account exists. Resetting ends every session.
- People can see where they are signed in and end any session.
- Login, registration and recovery are rate limited by address and by account.

## Secrets

- Provider keys and MCP server credentials are encrypted at rest with `CREDENTIAL_ENCRYPTION_KEY` (Fernet).
  The API returns at most the last four characters of a provider key, and never a stored credential.
- Log events, stored tool arguments and tool output pass through a redaction filter. Redaction works on
  known field names and key formats. It is a safety net and does not make it safe to paste secrets into
  prompts.
- The encryption key can be rotated without entering provider keys again: see
  [rotate_credentials.py](apps/api/scripts/rotate_credentials.py). Keep the old key until all waiting runs have ended,
  because their saved state is encrypted with it.
- `scripts/bootstrap_env.py` generates every local secret. `.env` is never committed.

## Agents and tools

- A model chooses a tool by name. Whether that tool may run is decided by code, from the configuration of
  the agent version.
- Tool arguments are validated against the tool's JSON Schema. A call that was cut off by the output limit
  is never executed.
- Built-in tools are pure functions without network, file or shell access. Agents cannot run code.
- Tool output is data. It goes back to the model as a tool result and never changes permissions.
- Runs are bounded by steps, tokens and time.

## API keys and webhooks

- An API key is shown once. Only its hash is stored. It can start and read runs of deployments and nothing else, and it
  reads only the runs it started. Keys can expire and can be revoked at once.
- Callers of a deployment see its answer, not the tool calls, the model calls, the steps of a workflow or the internal
  configuration.
- Webhook secrets are encrypted at rest. Requests are signed and carry a timestamp against replays. They contain no
  input, no output and nothing about the action that waits for an approval.
- Webhooks go to public `https` addresses only, with the same check on every connection as for MCP servers, and
  redirects are not followed. Exceptions need an entry in `WEBHOOK_ALLOWED_HOSTS`.
- An organization can lower the limits of its plan. Only the operator can raise a plan's limits, with a script that
  uses the database owner role.

## Approvals

- A tool can require an approval for every call, and a workflow can ask for one before a step. Only owners and
  admins decide. No code that executes runs is able to approve.
- An approval covers one exact action. If the tool or its arguments change afterwards, the action does not run.
- The first decision is final. Without one, the request expires after 72 hours, or after the time set in the
  workflow step, and the action does not run.
- Whoever decides sees the action in full, with secrets redacted, even when it repeats a document they could not
  open themselves. An approval given without seeing the action would be worth nothing.

## Built-in assistants

- An assistant sees only what the person who asks may see. Role and membership are read again for every tool call,
  and the model cannot name another person or organization.
- An assistant changes nothing. It stores a proposal, which only that person can confirm, once and within 24 hours. The
  database does not let the application alter a stored proposal, and confirming checks every right again.
- Conversations and proposals are encrypted, and the database shows them only to the person they belong to.
  Text that is searched for is recorded unencrypted, as for other searches, and live events stay in Redis for up to
  two hours.
- A person keeps the passages quoted in their own conversation after losing access to the document.

## Documents and memory

- A document can be limited to roles and people. A search by an agent or a workflow applies the rights of the person
  who started the run, before anything is ranked. The model cannot change whose rights apply.
- What a run produced from a restricted document or from personal memory is hidden from everyone else: the output, the
  tool data, the steps of a workflow and the live events. Restricting a document later also covers earlier runs.
- Someone who may not read a run sees an error code and a general message instead of its error text. The name of a tool
  that the model asked for stays visible.
- Personal memory can be read only by its owner. The database enforces this, not only the application.
- Files are recognized by their content and read in a separate process with limits on time and size. The memory limit
  works on Linux and macOS only. Their names never become paths.
- Passages, memories and tool results are marked as data when they are sent to a model. This lowers the risk of prompt
  injection and does not remove it. Do not give an agent that reads untrusted documents a powerful tool without an
  approval.

## Export and deletion

- An export contains what the owner who requested it may see. Runs that used documents this person may not read are
  marked as hidden, without input and output. Credentials are never part of it. The archive is deleted after 24 hours.
- Deleting an organization needs its name and the password of an owner, and takes effect after seven days. It then
  removes every row and every file. The accounts of the members stay, and backups keep the data until they expire.

## Evaluation

- Results, exports and the review queue follow the same rule for hidden output as runs. Private output is never copied
  into a dataset.
- A judge receives answers as marked data. An answer can still influence it, so check its agreement with people.
- An agent that asks for an approval during an experiment is stopped. Experiments never approve anything.
- Exported CSV files are protected against formulas.

## MCP servers

An MCP server is code that someone else controls, so nothing it says is trusted.

- A discovered tool is disabled until a person with the `mcp:manage` permission reviews its exact definition.
  If the server changes the definition later, the tool is disabled again and the change is shown.
- The initial policy of a tool is that every call needs an approval. A tool can be limited to some projects.
- Every call checks again that the tool is enabled, reviewed and permitted for the project, whatever the
  saved agent version says.
- What a server claims about its tools, such as "read only", is shown but never decides anything.
- Definitions with invisible characters, external references or excessive size are refused. Argument schemas
  are evaluated with a bounded amount of work, and their regular expressions are not evaluated.
- Changing a server's address requires its credential to be entered again, so a stored credential is never
  sent to a new host. Credentials are removed from tool output and error messages.
- Local (stdio) servers come only from the operator's `MCP_STDIO_SERVERS` setting. Organizations never supply
  a command.

## Outbound requests

The addresses of hosted providers are fixed in code. An organization can only register an Ollama server
whose `host:port` is listed in `OLLAMA_ALLOWED_HOSTS`. Leave that setting empty in a shared deployment.

MCP servers may have any public `https` address. Private, loopback, link-local and cloud metadata addresses
are refused. The check applies to the address that is actually connected to, on every connection and
redirect, so DNS cannot be used to get around it. Response size and time are limited. Exceptions need an
entry in `MCP_ALLOWED_HOSTS`.

## Known limitations

- Email addresses are not verified. Password recovery needs an SMTP server and is hidden without one.
- There is no multi-factor authentication or single sign-on.
- A person cannot delete their own account. An operator has to do that in the database.
- The Content-Security-Policy allows inline scripts, because prerendered pages cannot carry a nonce.
- Prompt injection cannot be fully prevented. The controls above limit what a manipulated model can do;
  they do not stop it from giving a wrong answer.
