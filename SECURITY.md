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

- Provider keys are encrypted at rest with `CREDENTIAL_ENCRYPTION_KEY` (Fernet). The API returns only the
  last four characters, and the browser never receives a key.
- Log events, stored tool arguments and tool output pass through a redaction filter. Redaction works on
  known field names and key formats. It is a safety net and does not make it safe to paste secrets into
  prompts.
- The encryption key can be rotated without entering provider keys again: see
  [rotate_credentials.py](apps/api/scripts/rotate_credentials.py).
- `scripts/bootstrap_env.py` generates every local secret. `.env` is never committed.

## Agents and tools

- A model chooses a tool by name. Whether that tool may run is decided by code, from the configuration of
  the agent version.
- Tool arguments are validated against the tool's JSON Schema. A call that was cut off by the output limit
  is never executed.
- Built-in tools are pure functions without network, file or shell access. Agents cannot run code.
- Tool output is data. It goes back to the model as a tool result and never changes permissions.
- Runs are bounded by steps, tokens and time.

## Outbound requests

The addresses of hosted providers are fixed in code. An organization can only register an Ollama server
whose `host:port` is listed in `OLLAMA_ALLOWED_HOSTS`. Leave that setting empty in a shared deployment.

## Known limitations

- Email addresses are not verified. Password recovery needs an SMTP server and is hidden without one.
- There is no multi-factor authentication or single sign-on.
- The Content-Security-Policy allows inline scripts, because prerendered pages cannot carry a nonce.
- Prompt injection cannot be fully prevented. The controls above limit what a manipulated model can do;
  they do not stop it from giving a wrong answer.
