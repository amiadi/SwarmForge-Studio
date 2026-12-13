# SwarmForge Studio — Technical reference

The deep-dive companion to the [README](../README.md): how each layer works,
why it was built that way, and every configuration knob. For the phased
plan and the reasoning behind each decision, see [ROADMAP.md](../ROADMAP.md).

Contents:
- [LLM providers](#llm-providers-appproviders)
- [Agent orchestration](#agent-orchestration-appagents-appdurable)
- [API / SaaS layer](#api--saas-layer-appapi)
- [Auth & multi-tenancy](#auth--multi-tenancy-appapiauthpy)
- [Integrations](#integrations-appconnectors-apptoolspluginspy-phase-4)

## LLM providers (`app/providers`)

BYOK (bring your own API key) works for any vendor litellm supports, via an
`ApiKeyCredential(api_key=...)` and a `vendor/model` string, e.g.:
- `anthropic/claude-sonnet-5-5`
- `openai/gpt-5`
- `openrouter/<any model OpenRouter lists>`
- `zai/glm-4.6` (Z.AI / Zhipu GLM)
- `qwencloud/qwen-max` or `dashscope/qwen-max` (Qwen)

BYOS (bring your own subscription) exists only for OpenAI today, via
`SubscriptionCredential(provider="openai", access_token=...)` — see
`app/subscriptions/openai_chatgpt.py`. Anthropic's terms forbid third-party
use of Claude.ai/Claude Code subscription tokens, and Google has no
equivalent for Gemini Advanced, so BYOK is the only option for those two.

Local models (self-hosted, often no account or API key needed) work the
same way via `LocalCredential(api_base=...)`, for any server speaking an
OpenAI-compatible API — Ollama, vLLM, LM Studio, llama.cpp's server, etc.
`model` still carries a litellm provider prefix matching the server's API
shape, e.g.:
- `ollama/llama3.1` against Ollama's native API (`api_base="http://localhost:11434"`)
- `openai/<model-name>` against an OpenAI-compatible server like vLLM or LM Studio

`api_key` on `LocalCredential` is optional — most local servers don't check
one — but pass it when yours does, e.g. a vLLM server started with
`--api-key <key>`: `LocalCredential(api_base="http://localhost:8000/v1", api_key="<key>")`
sends it as the `Authorization: Bearer <key>` header vLLM checks.

A fourth kind, `kind="platform"` (Phase 4, `app/api/schemas.py`'s
`CredentialIn`), lets the API layer use its own key for a named
free-tier provider (`qwencloud`, `zai`, `openrouter`) instead of the
caller's — but only for the one org named in `SWARMFORGE_UNLIMITED_ORG_ID`
(see "Auth & multi-tenancy" below); every other org gets a 403 and must
bring its own key for that provider, same as any other BYOK vendor. This
is deliberately *not* "free for everyone": these providers' free tiers
carry rate limits that would be shared across every org on the platform,
and some providers' terms restrict serving third-party traffic through
one account's key — worth re-checking before relying on one in
production. `SWARMFORGE_PLATFORM_API_KEYS` (a JSON object, e.g.
`{"qwencloud": "sk-..."}`) supplies the actual keys; unset, "platform"
credentials are accepted syntactically but entitled to nothing.

## Agent orchestration (`app/agents`, `app/durable`)

`app/agents/graph.py` runs a sequence of `AgentSpec`s (name/model/
system_prompt, optional `tools`) as a LangGraph `StateGraph`, in-process.
By default each agent sees the task plus every prior agent's output and
hands off to the next; an agent can also set `router(state) -> name | None`
to jump to any other agent or loop back instead, turning the pipeline into
a dynamic/supervisor-style graph. `build_swarm_graph(..., max_steps=50)`
bounds total agent turns so a routing bug (or an intentionally cyclic
graph) can't run forever. A failed call, or a router naming an unknown
agent, stops the run with `error` set rather than crashing and losing
completed steps. An agent with `tools` (`app/tools/`) runs a bounded
tool-calling loop (`app/agents/turn.py`) — over BYOK, local models, and the
OpenAI BYOS provider alike (the BYOS provider translates tools and tool
calls to and from the Responses API's `function_call` /
`function_call_output` items).

`app/durable` is the same pipeline shape, including dynamic routing: each
agent's turn (model calls and any tool calls, via the same `run_agent_turn`
loop) runs as a retried Temporal activity, and the run survives a worker
crash/restart — self-hosted Temporal only (no Temporal Cloud). Only
transient failures are retried (a provider's 429 or 5xx, timeouts,
dropped connections): up to 5 attempts with exponential backoff (1s, 2s,
4s, 8s). Permanent ones — an invalid or revoked key, an unknown model, a
malformed request, a missing credential field, an unregistered tool or
router, `max_tool_rounds` exhausted — are raised as non-retryable
(`app/durable/errors.py`), so the run reports them on the first attempt
instead of after the whole retry budget. Agents are
described as `SwarmAgentConfig` (`tool_names`, not `ToolSpec`s — a tool's
handler is a Python callable and can't cross Temporal's serialization
boundary); call `app.tools.register_tool(...)` for each tool before
starting the worker so the activity can resolve a name back to its
handler. `SwarmAgentConfig.router_name` is the Temporal counterpart to the
LangGraph side's `AgentSpec.router`: it names a routing callable registered
with `app.agents.register_router(...)`, resolved by a `resolve_route`
activity that builds the same state-dict shape as the LangGraph graph's
`SwarmState` — **write one router function and register it once; it works
unchanged on both executors**. `SwarmWorkflowInput.max_steps` (default 50)
bounds total turns the same way `build_swarm_graph`'s `max_steps` does.
`app/durable/client.py`'s `submit_swarm_run(...)` starts a `SwarmWorkflow`
run and awaits its result — the client half of the worker below. For local
development:
```bash
docker compose -f docker-compose.temporal.yml up   # Temporal server + UI on :8080
python -m app.durable.worker                       # worker, reads TEMPORAL_ADDRESS (default localhost:7233)
```
```python
from app.durable import SwarmAgentConfig, SwarmWorkflowInput, submit_swarm_run

result = await submit_swarm_run(
    SwarmWorkflowInput(
        task="...",
        agents=[SwarmAgentConfig(name="planner", model="gpt-5", system_prompt="...")],
        credential_kind="api_key",
        api_key="...",
    )
)
```

## API / SaaS layer (`app/api`)

Phase 2: a FastAPI HTTP API wrapping the orchestration core, so a swarm
can be defined and run over HTTP instead of only from Python. Temporal
(already the durable-execution engine from Phase 1c) also serves as the
job queue here — `POST /v1/swarms/{id}/runs` starts a `SwarmWorkflow` run
and returns immediately with the Temporal workflow id, instead of
standing up a second queue (Redis/Celery) for the same job. A swarm
definition and its runs are persisted in Postgres (`app/api/models.py`);
a run's credential (`api_key`/`api_base`/etc.) is accepted on the request
that starts it and handed straight to `SwarmWorkflowInput` — never
written to the database, matching the no-stored-credentials rule the
provider layer already follows.

Endpoints:
- `POST /v1/swarms` — define a reusable swarm (agents, `max_steps`)
- `GET /v1/swarms`, `GET /v1/swarms/{id}` — list (paged, see below) /
  fetch a definition
- `POST /v1/swarms/{id}/runs` — start a run; body is `{"task": "...",
  "credential": {"kind": "api_key" | "subscription" | "local", ...}}`
  (same three kinds `RunAgentStepInput.to_credential` understands)
- `GET /v1/swarms/{id}/runs` — list a swarm's runs (paged, see below)
- `GET /v1/runs/{id}` — fetch one run; if it's still `pending`/`running`,
  this is also what syncs its status/result from Temporal (write-through
  on read, not a background poller)
- `GET /v1/runs/{id}/events` — follow one run live, as Server-Sent Events
  (`text/event-stream`): an `event: run` with the same JSON as
  `GET /v1/runs/{id}` right away, another on every status change, then the
  stream closes once the run is `succeeded` or `failed`. A `: keep-alive`
  comment goes out while nothing changes. The open stream re-syncs from
  Temporal every `SWARMFORGE_RUN_EVENTS_POLL_SECONDS` (default 2), keep-alives
  every `SWARMFORGE_RUN_EVENTS_HEARTBEAT_SECONDS` (default 15). Browsers'
  built-in `EventSource` can't send the bearer token, so read it with
  `fetch()` or an SSE client that supports headers.

A run's final status is written with a conditional update (only from
`pending`/`running`), so however many readers sync the same run at once,
its outbound webhooks fire exactly once. Note that those webhooks still
fire when a run is first read after it finishes (a `GET`, or an open
event stream), not on their own.

Both list endpoints take `limit` (1–500, default 100) and `offset`
(default 0) query parameters, oldest first, and return the total number of
matching rows in an `X-Total-Count` response header; the body stays a
plain JSON list. Fetch the next page with `offset=<offset + limit>` until
you've seen `X-Total-Count` rows.

Rate limits (`app/api/ratelimit.py`): every authenticated `/v1/*` call
counts against the caller's org, `SWARMFORGE_API_RATE_LIMIT_PER_MINUTE`
(default 300), and every inbound webhook call counts against the endpoint
it hit (one trigger token, or one GitHub/Slack connection),
`SWARMFORGE_WEBHOOK_RATE_LIMIT_PER_MINUTE` (default 60). Both are token
buckets, so short bursts up to the limit are fine; over it, the response is
`429 Too Many Requests` with a `Retry-After` header in seconds. `0` turns a
limit off. Counters live in each API process's memory, so with several
replicas or workers each one counts separately.

Health checks (no auth, no rate limit): `GET /healthz` is liveness only
(the process is up) and touches no dependency, so a database outage never
gets the API container restarted. `GET /readyz` is readiness: it checks
Postgres (`SELECT 1`) and Temporal (its gRPC health check) in parallel,
3 seconds each, and returns 200 `{"status": "ok", "checks": {...}}` or 503
naming which one is `unavailable` (details go to the log, not the
response). Point a load balancer's or orchestrator's readiness probe at
`/readyz` and its liveness probe at `/healthz`.

Every endpoint above requires a bearer token and is scoped to the
caller's organization — see "Auth & multi-tenancy" below.

For local development, running the whole stack at once
(`docker compose up -d --build`, see the README's Quick start) is simplest; to run just this
layer against infra you already have:
```bash
docker compose -f docker-compose.api.yml up -d   # Postgres for swarm/run metadata, on :5433
alembic upgrade head                             # create swarm_definitions/runs tables
docker compose -f docker-compose.temporal.yml up -d && python -m app.durable.worker  # Phase 1c, see above
uvicorn app.api.main:app --reload
```

## Auth & multi-tenancy (`app/api/auth.py`)

Phase 3: every `/v1/*` endpoint requires a bearer access token, issued by
a self-hosted [Zitadel](https://zitadel.com) instance — this app never
handles a password or issues a token itself, only verifies one Zitadel
already issued (standard OIDC resource-server role). A request's org and
role come from two claims Zitadel puts on the token:
- `urn:zitadel:iam:user:resourceowner:id` — the id of the Zitadel
  **organization** the user belongs to. Every swarm and run is scoped by
  this (`org_id` on both tables) — an org never sees another org's data;
  fetching another org's swarm/run by id 404s, the same as a nonexistent
  one, rather than leaking that it exists elsewhere.
- `urn:zitadel:iam:org:project:roles` — role grants from this app's own
  Zitadel **Project**, which defines three roles: `admin` > `editor` >
  `viewer` (each implies the ones below it). Creating a swarm or starting
  a run needs `editor`+; reading needs `viewer`+.

**Why Zitadel, and why this topology:** self-hosted, to match the
self-hosted-Temporal decision already made in Phase 1c rather than
taking on an external auth vendor. Zitadel's current version splits its
login UI into its own service (`zitadel-login`), separate from the
main API/console (`zitadel`) — that's Zitadel's own architecture. Its
official quickstart puts a Traefik reverse proxy in front of both so
they share one origin; `docker-compose.yml` here skips Traefik (one
less moving part to deploy/maintain) by pointing `zitadel`'s
login-redirect URLs straight at `zitadel-login`'s own published port
instead. Fine for local dev and small deployments; a production
rollout behind one public domain would still want a real reverse proxy
unifying them — see
[Zitadel's nginx guide](https://zitadel.com/docs/self-hosting/manage/reverseproxy/nginx).

### One-time setup, after first bringing the stack up

1. Open the console at `http://localhost:8081/ui/console` and sign in
   with the default admin (`zitadel-admin@zitadel.localhost` /
   `Password1!`, prompted to change it on first login) — this is the
   login UI at `http://localhost:3001` redirecting back to the console,
   working the way an end user's login will too.
2. **Projects → Create New Project** — name it anything (e.g.
   "SwarmForge Studio API"). Note its Project ID.
3. Inside the project, **Roles → New**, add three: `admin`, `editor`,
   `viewer` (key = what the API checks; display name is cosmetic).
4. **Role Assignments → New** — grant a user one of those roles for
   their organization. Repeat per user; a user in a different Zitadel
   organization is automatically isolated from this one's swarms/runs.
5. Register an application in the project (native or web, with PKCE) for
   whatever's calling the API, and have it request an access token via
   Zitadel's standard OIDC Authorization Code flow — the resulting
   token is what callers send as `Authorization: Bearer <token>`.

### A ready-to-use environment out of the box

`deploy/seed_admin_org.py` automates steps 2–4 above (and creates the
org and an admin user too), so there's a working org/project/roles/admin
immediately instead of starting from zero. It needs a Zitadel
service-account Personal Access Token with the `IAM_OWNER` role first —
Zitadel has no bootstrap-time way to hand one out itself, so that part
is a one-time manual step (console → Users → Service Accounts → New →
its own Personal Access Tokens → New; then Instance Settings → add it as
an `Iam Owner`) spelled out in full in the script's own docstring. Then:

```bash
ZITADEL_SEED_PAT=<token> python -m deploy.seed_admin_org
```

This creates an org ("SwarmForge Platform" by default), the
"SwarmForge Studio API" project with its three roles, and an admin user
holding the `admin` role — with a freshly generated password, printed
once (never hardcoded, never stored) and required to change on first
login. Pass `--user-email` and `--username` to choose who that admin is
(e.g. `--user-email admin@example.com --username admin`; the script's
built-in defaults are the maintainer's own account), and `--org-name`,
`--project-name` or `--role` to seed something else. Set
`SWARMFORGE_UNLIMITED_ORG_ID` (see the credentials section above) to the
org id it prints, to also give that org the platform's own keys for the
free-tier connectors.

### Configuration (`app/api/config.py`)

- `SWARMFORGE_ZITADEL_ISSUER` — Zitadel's externally-visible URL; must
  match the `iss` claim on its tokens exactly (Zitadel is multi-tenant
  and resolves which instance a request is for from the request's own
  `Host` header, not the URL — so this is also the `Host` header every
  request to Zitadel, including the JWKS fetch below, must carry).
- `SWARMFORGE_ZITADEL_JWKS_URL` — overrides *where* the JWKS is fetched
  from, without changing the required `Host` header above. Needed in
  Docker Compose: "localhost" (the issuer seen by browsers/API callers)
  means something different from inside the `api` container than it
  does on the host, so the JWKS has to be fetched from the `zitadel`
  service's own docker-network address instead
  (`docker-compose.yml` sets this already).

## Integrations (`app/connectors`, `app/tools/plugins.py`; Phase 4)

An org's connection to an external system — a GitHub token, a Slack bot
token, a webhook — is stored (encrypted at rest, `app/api/secrets.py`)
as a `Connection` (`app/api/models.py`), scoped by `org_id` the same way
a swarm or run is. This is a deliberately different rule than an LLM run
credential (never stored — see "LLM providers" above): a connector
credential has no per-request caller to supply it fresh, since the
platform itself uses it later, unattended, to react to a webhook or post
a message. `SWARMFORGE_SECRETS_KEY` (generate with
`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`)
has to be set before creating or reading one.

`POST/GET/DELETE /v1/connections` manage them (`editor`+ to create,
`admin`+ to delete). Four kinds:
- **`github`**: `secret.token` (a PAT or GitHub App installation token)
  for `app.connectors.github.GitHubConnector`'s API calls (create an
  issue, comment on a PR, read a file); `secret.webhook_secret` to
  verify `POST /v1/webhooks/github/{connection_id}`'s
  `X-Hub-Signature-256` HMAC. `config.swarm_id` + `secret.run_credential`
  (shaped like `RunCreate.credential`) make a `pull_request`
  opened/reopened event trigger a run automatically.
- **`slack`**: `secret.bot_token` + `secret.signing_secret`, the same
  pattern — `POST /v1/webhooks/slack/{connection_id}` verifies Slack's
  `X-Slack-Signature`/`X-Slack-Request-Timestamp` HMAC on a slash
  command, acks within Slack's 3-second window, and posts the run's
  result back to the channel once it finishes (polling in the
  background — see `app/api/routers/webhooks.py`'s
  `_run_and_post_to_slack`).
- **`webhook_inbound`**: for anything else that isn't a human with a
  Zitadel login (a CI job, another SaaS) — `POST
  /v1/webhooks/trigger/{token}` with `{"task": "...", "credential":
  {...}}` (the credential's optional if the connection already has a
  stored `run_credential`) starts a run. The token is generated
  server-side and shown exactly once at creation; only its sha256 is
  stored, so losing it means creating a new connection.
- **`webhook_outbound`**: `config.callback_url` — every run belonging to
  the org that completes gets POSTed there (`{run_id, swarm_id, status,
  result, error}`), best-effort; a broken callback is logged, never
  fails the run itself.

Third-party tools (`app/tools/plugins.py`) don't need core-repo changes:
a separately pip-installed package declares a `swarmforge.tools` entry
point in its own `pyproject.toml`,
```toml
[project.entry-points."swarmforge.tools"]
my_tools = "my_package.tools:get_tools"
```
pointing at a `ToolSpec`, an iterable of them, or a zero-argument
callable returning either — `app/durable/worker.py` discovers and
registers every one automatically on startup, the same as a tool
registered directly in this repo.
