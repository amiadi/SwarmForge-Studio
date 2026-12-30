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
- [Personal service connections](#personal-service-connections-appintegrations-phase-8)
- [Security & compliance](#security--compliance-appsecurity-phase-5)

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
instead of after the whole retry budget. A retried turn whose agent has a tool
that writes to another service (`external_write`, such as `email_send`)
doesn't start over: the activity keeps a journal of the turn
(`app/durable/turn_journal.py`, table `turn_checkpoints`, migration
0014), saved right before and right after each such write, and a retry
carries on after the last write, so it isn't sent twice. A write that
started and was never confirmed finished (the worker stopped in between)
stops the turn with a non-retryable `WriteOutcomeUnknown` instead of
running again. The journal holds the turn's messages after the system
prompt and the task, encrypted with the key ring, and is deleted when the
turn finishes.

A turn may take as long as its swarm's `turn_timeout_seconds` (default
300, at least 60, at most `SWARMFORGE_MAX_TURN_TIMEOUT_SECONDS`, 3600;
migration 0022). The turn keeps its own clock (`TurnLimit`,
`app/agents/turn.py`): it's checked before each model and tool call, and
each model call gets only the time that is left. When it runs out the run
fails with a non-retryable `TurnTimedOut` that says so, since the same
work would take about as long again. Temporal's own limit on the activity
is only a backstop behind it. While a turn runs, its activity sends a
heartbeat every 10 seconds; after 60 seconds without one
(`HEARTBEAT_TIMEOUT`, `app/durable/workflows.py`) its worker counts as dead and the
turn goes to another one, however long it was allowed. A cancelled or
timed-out turn's thread can't be killed, but starts no further call. A
local model server gets each request once: the OpenAI client's own
retries, which would have it work on three copies, are off.

Agents are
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
a run's credential is either a saved model credential (see "Saved model
credentials" below — only its id reaches the workflow) or one sent inline
with the request that starts it (`api_key`/`api_base`/etc.), which is
handed straight to `SwarmWorkflowInput` and never written to the
database. Everything handed to Temporal is encrypted (see "Temporal
payload encryption" below).

Endpoints:
- `POST /v1/swarms` — define a reusable swarm (agents, `max_steps`,
  `turn_timeout_seconds`)
- `GET /v1/swarms`, `GET /v1/swarms/{id}` — list (paged, see below) /
  fetch a definition; a definition has a `version` (1 when created, one
  higher on every edit), also sent as the `ETag` header
- `PUT /v1/swarms/{id}` — replace a definition (same body as `POST`);
  `PATCH /v1/swarms/{id}` — change only the fields sent (`name`,
  `description`, `agents`, `max_steps`, `turn_timeout_seconds`; `agents`
  is always the whole new list). `editor` or above. Send `If-Match: "<version>"` to make the
  edit conditional on the version you last read: a newer version gives
  `412`, so two people editing at once can't overwrite each other. A
  taken name is `409`; agents the org's tool policy refuses are `403`.
  Runs already going keep the agents they started with; the next run
  uses the edit, and each run's `swarm_version` says which version it
  ran (migration 0008). Edits are in the audit log as `swarm.update`.
- `POST /v1/swarms/{id}/runs` — start a run; body is `{"task": "..."}`
  to use the org's default saved model credential, or `{"task": "...",
  "credential": {"kind": "stored", "credential_id": "..."}}` for another
  saved one, or `{"task": "...", "credential": {"kind": "api_key" |
  "subscription" | "local", ...}}` to send one inline (same three kinds
  `RunAgentStepInput.to_credential` understands). The run's
  `credential_id` says which saved credential it used.
- `GET /v1/swarms/{id}/runs` — list a swarm's runs (paged, see below)
- `GET /v1/runs/{id}` — fetch one run; if it's still `pending`/`running`,
  this is also what syncs its status/result from Temporal (write-through
  on read, not a background poller). Its `usage` adds up the run's model
  calls: `model_calls`, `input_tokens`, `output_tokens`, `cost_usd` (the
  calls with a known price) and `priced_calls`. The worker writes one
  `run_usage` row per model call (migration 0015, no content), next to
  its `model_response` event; cost is estimated from litellm's list
  prices (`app/providers/costs.py`), 0 for a local server and null for a
  subscription or an unknown model. The stream's `run` events and the
  lists leave `usage` null
- `GET /v1/runs/{id}/events` — follow one run live, as Server-Sent Events
  (`text/event-stream`): an `event: run` with the same JSON as
  `GET /v1/runs/{id}` right away and again on every status change, and,
  in between, one event per thing an agent did (see "Live agent events"
  below). It replays what already happened first, so a viewer who joins
  midway sees the run from the start; a client that reconnects with a
  `Last-Event-ID` header, or `?after=<id>`, gets only what came after.
  The stream closes once the run is `succeeded` or `failed`, after every
  agent event. A `: keep-alive` comment goes out while nothing changes.
  The open stream checks for new events and re-syncs from Temporal every
  `SWARMFORGE_RUN_EVENTS_POLL_SECONDS` (default 2), keep-alives every
  `SWARMFORGE_RUN_EVENTS_HEARTBEAT_SECONDS` (default 15). Browsers'
  built-in `EventSource` can't send the bearer token, so read it with
  `fetch()` or an SSE client that supports headers.
- `GET /v1/runs/{id}/timeline?after=&limit=` — the same agent events as a
  JSON list (oldest first, up to 1000 a page), for loading a finished
  run's history in one request

### Scheduled runs

A swarm can run by itself on a schedule (`app/api/schedules.py`,
`app/api/routers/schedules.py`, migration 0010). Each schedule is a row
in `schedules` (task, saved `credential_id` or none for the scope's
default, `spec`, `timezone`, `enabled`, `created_by`, and what its last
firing did) and a Temporal Schedule with the id
`swarmforge-schedule-<id>`. Temporal's copy holds only the timing and
the row's id, never the task or a key; it is rebuilt from the row every
time the row's timing, time zone or pause state is saved, and a change
Temporal refuses isn't saved (`503` if Temporal can't be reached, `400`
if it refuses the spec).

`spec` is one of `{"kind": "once", "date": "YYYY-MM-DD", "time":
"HH:MM"}` (a calendar spec with one remaining action), `{"kind":
"daily", "time"}`, `{"kind": "weekly", "days": [0-6], "time"}` (0 is
Sunday, as in Temporal), `{"kind": "monthly", "day": 1-31, "time"}` and
`{"kind": "cron", "cron": "<5 fields>"}`, all read in `timezone` (an
IANA name). Overlap policy skip; catch-up window 15 minutes.

When it fires, Temporal starts `ScheduledRunWorkflow`
(`app/durable/scheduled_workflow.py`) on the swarm task queue; its one
activity, `start_scheduled_run` (`app/durable/scheduled_activity.py`,
registered on the worker), reads the row and calls the same
`service.start_run` as the API, with the worker's own Temporal client,
`owner_user_id=created_by`, `trigger="schedule"` and the run's
`schedule_id`. It skips the firing, and says why in the row's
`last_error` and the audit log (`schedule.fire`, actor `system`), when
the run it started last is still going, or no run can start (no
credential, the tool policy, the swarm gone); a firing whose row is gone
deletes its Temporal schedule. Deleting a swarm deletes its schedules.
Before it starts anything it asks Zitadel (`api_key_owners.owner`)
about the person the schedule runs as and works out their level on the
swarm: when they are gone, have no role or are below `run`, it pauses
the schedule in the row and in Temporal (`handle.pause`) and writes
`schedule.pause`; when Zitadel can't answer or the account is locked it
skips that firing only. Without a Zitadel service account the role is
taken to be `editor`.

Endpoints (`view` reads; your own schedules need `run` on the swarm,
anyone's need `edit`; all in the audit log as
`schedule.create`/`update`/`delete`):
- `GET /v1/swarms/{id}/schedules` — each with `next_runs` (up to three,
  from Temporal), `last_run_id`, `last_run_status`, `last_fired_at`,
  `last_error`, and `scheduler`: `ok`, `missing` (Temporal lost it;
  `PATCH` with `{}` recreates it) or `unreachable`
- `POST /v1/swarms/{id}/schedules` — `{name, task, spec, timezone,
  credential_id?, enabled?}`; a one-time schedule must be in the future
- `PATCH /v1/swarms/{id}/schedules/{sid}` — only the fields sent;
  `{"enabled": false}` pauses, `true` resumes, `{"run_as_me": true}`
  makes it run as the caller
- `DELETE /v1/swarms/{id}/schedules/{sid}`
- `POST /v1/swarms/{id}/schedules/{sid}/run` — start its task now, as
  the caller

### Teams and swarm access (`app/api/access.py`, `app/api/teams.py`)

Migration 0013 adds `teams`, `team_members` (with `maintainer`) and
`resource_grants` (`resource_type` "swarm", `principal_type`
user/team/org, `level` view/run/edit/own, optional `expires_at` and
`reason`; one grant per principal and swarm), and gives
`swarm_definitions` `visibility` (private/org/restricted), `org_level`
(view/run/edit/by_role), `owner_team_id` and `sponsor_id`. Existing
rows get `org` and `by_role`, so they behave as before; new swarms are
`private` with their maker as sponsor.

`access.work_out(swarm, person, grants, now)` is the one place a level
is decided: the highest of the person's live grants (their own, their
teams', the org's), sponsor (`own`), owner team (`edit`, maintainers
`own`), the org level and the admin role (`own`) — the last three not
on restricted swarms — capped by the role (`viewer` at `run`). A
personal space owns everything. `access.require(session, request,
user, swarm_id, minimum)` is what the routers call: 404 when the
person has no level, 403 and `authz.denied` (`required:
swarm:<level>`) when it's too low. Listing swarms and runs filters by
`access.levels`. A run's trace (timeline, step events) needs `edit`
or being its starter (`access.can_see_trace`); `RunRead.trace_visible`
says which.

Routers: `/v1/teams` (`app/api/routers/teams.py`) and
`/v1/swarms/{id}/access`, `/v1/access` (`app/api/routers/access.py`);
chapter 6 of the manual lists them. Removing an org member calls
`teams.forget_person`, which takes them off teams, drops their grants
and clears them as sponsor (`team.member.forget`).

### Can this swarm run? (`/v1/swarms/{id}/readiness`)

`app/api/readiness.py` runs, without starting anything, the checks a run
would hit in `service.start_run`: the caller's level (`run` or more),
agents, a saved model key (the one `?credential_id=` names, or the
space's default), and the org's tool policy for every agent's tools. It
needs `view` and returns `ready`, the caller's `level` and `missing`:
each with a `code` (`no_access`, `no_agents`, `no_model_key`,
`no_default_key`, `key_not_found`, `tool_refused`), `detail`, the
interface page that fixes it (`fix`) and whether the caller can
(`can_fix`). The run form uses it to turn **Start run** off with the
reasons.

### The home page's "needs you" list (`/v1/attention`)

`app/api/attention.py` gathers, for the caller in their current space:
failed runs of the last 7 days (theirs, or of swarms where they have
`edit`), schedules paused by the owner check (`last_error` starting
`paused:`) or whose last firing started no run (`edit` on the swarm or
the schedule's maker), their own API keys expiring within 14 days or
expired in the last 7, and non-legacy swarms with no sponsor (org admins
and `own`). Each item has a key built from what it's about and, for
schedules and keys, the firing or expiry time, so a new failure isn't
hidden by an old clearing. `GET /v1/attention` returns `items` (most
pressing first) and how many were cleared; `POST
/v1/attention/dismissals {key}` clears one for the caller,
`DELETE /v1/attention/dismissals` brings them back (table
`attention_dismissals`, migration 0017; clearings older than 30 days are
forgotten).

### Live agent events

Each agent turn runs as one Temporal activity, so the activity itself
records what happens inside it (`app/durable/run_events.py`, table
`run_events`, migration 0007) and the event stream above sends those
rows as they arrive. Every event has `id` (orders the run's events, and
is the SSE `id:`), `type`, `agent`, `step` (the turn's number in the
run), `attempt` (a retried turn's events have a higher attempt) and
`data`:

| `type` | `data` |
| --- | --- |
| `agent_started` | `model`, `tools` |
| `model_response` | `round`, `model`, `content`, `tool_calls` (`id`, `name`, `arguments`), `usage` (`input` and `output` tokens, estimated `cost_usd`, each null when unknown); the last one of a turn has no tool calls |
| `tool_call` | `round`, `call_id`, `tool`, `arguments` |
| `tool_result` | `round`, `call_id`, `tool`, `outcome` (`ok`, `error`, `timeout`, `unknown_tool`), `result`, `duration_ms` |
| `agent_finished` | `output`, `duration_ms` |
| `agent_failed` | `error`, `error_type`, `retryable`, `duration_ms` |
| `routed` | `next_agent` (null = the default next agent) |
| `turn_resumed` | `round`, `pending_tool_calls`: a retried turn carrying on after its last write instead of starting over |

Who can read them: whoever can read the run (its org's `viewer`s and up,
or the one user of a personal scope). What they hold: never a credential,
the system prompt or the task; every string is redacted like the audit
log's details and cut to `SWARMFORGE_RUN_EVENT_MAX_CHARS` (default 4000).
`SWARMFORGE_RUN_EVENTS_DETAIL=metadata` (on the worker) keeps no content
at all, only names, outcomes, sizes and timings. Payloads are encrypted
at rest with the secrets key ring, and key rotation (`python -m
app.security.secrets_cli`) re-encrypts them with the rest. Writing an
event is best-effort: a failed write is logged and never fails the run.
Events are kept as long as their run; there's no retention job yet.

A run's final status is written with a conditional update (only from
`pending`/`running`), so however many readers sync the same run at once,
its outbound webhooks fire exactly once. Note that those webhooks still
fire when a run is first read after it finishes (a `GET`, or an open
event stream), not on their own.

### Saved model credentials

`/v1/model-credentials` (`app/api/model_credentials.py`, migration 0006)
keeps an org's model keys so runs don't have to send one each time. A
user who belongs to no org keeps their own, under their personal scope.

- `POST /v1/model-credentials` — save one (`admin`, or the personal
  user). `{"name", "kind": "api_key", "provider", "api_key"}` for a
  vendor key, or `{"name", "kind": "local", "provider": "vllm",
  "api_base": "http://vllm-host:8010/v1", "api_key"?}` for a self-hosted
  OpenAI-compatible server (vLLM, Ollama, LM Studio), where the key is
  optional. `"is_default": true` makes it the one runs use when they name
  none; the first one saved becomes the default anyway.
- `GET /v1/model-credentials`, `GET /v1/model-credentials/{id}` — any
  member. Never return the key: `has_api_key` and `secret_hint` (its
  last four characters) instead.
- `PATCH /v1/model-credentials/{id}` — rename, change `api_base`, replace
  the key (`api_key`), drop it (`clear_api_key`, local only), or make it
  the default (`admin`).
- `DELETE /v1/model-credentials/{id}` (`admin`). A run already using it
  fails at its next agent step with a clear, non-retried error.
- `POST /v1/model-credentials/{id}/check` (`admin`, local only) — asks
  the server for `GET {api_base}/models` (with `/v1` added when the
  address has no path) with the saved key, falls back to Ollama's
  `GET /api/tags` on a 404, and returns the model ids, to confirm the
  address and key work.
- `GET /v1/model-credentials/{id}/models` (`editor`, local only) — the
  same model list, for the swarm editor's model picker.

Agents that use a local server name their model with a litellm prefix
matching its API, e.g. `openai/<served model name>` for vLLM or
Ollama. `app/providers/local_models.route()` adds `openai/` to a name
with no known prefix and fits the address to the prefix: `/v1` for
OpenAI-compatible prefixes, the server root for `ollama/` and
`ollama_chat/`. In the
development stack a server on the same machine is reachable as
`http://host.docker.internal:<port>/v1`.

The key is encrypted with the secrets key ring (Fernet, same as
connector tokens) and every query filters by the caller's org. A run
carries only `credential_kind="stored"`, the credential's id and its
org; the worker reads and decrypts the key inside the activity
(`app/durable/stored_credentials.py`), checking that the credential
belongs to the run's org. So the worker needs `SWARMFORGE_DATABASE_URL`
and the same key ring as the API. Saving, changing and deleting are
audited (`model_credential.*`), without the key. `python -m
app.security.secrets_cli rotate` re-encrypts these too.

### Temporal payload encryption

`app/durable/codec.py` is a Temporal payload codec that the API's client
and the worker both use. Every payload — workflow and activity inputs
and results, and error messages — is encrypted before it reaches the
Temporal server, so Temporal's database and UI hold only ciphertext (the
UI shows `binary/encrypted` payloads). It uses the secrets key ring by
default, or `SWARMFORGE_TEMPORAL_PAYLOAD_KEYS` if set.
`SWARMFORGE_TEMPORAL_PAYLOAD_ENCRYPTION` is `auto` (the default: encrypt
when a key is configured), `required` or `off`. Payloads written before
it was turned on still read back. The API and worker must be upgraded
together and share the keys. See docs/security/key-management.md for
rotation.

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

A fourth role, `system_admin`, is separate from the org roles: it runs
the deployment itself (`/v1/deployment/*`, `/admin/deployment`, Grafana
and the Temporal UI) and counts only when granted in the platform org
(`SWARMFORGE_PLATFORM_ORG_ID`, falling back to
`SWARMFORGE_UNLIMITED_ORG_ID`). `GET /v1/me` reports it as
`system_admin`. The project doesn't assert roles by itself, so clients
ask for each one by name in the scope
(`urn:zitadel:iam:org:project:role:<role>`). See
[the single sign-on guide](deployment/sso.md).

System administrators run the deployment's own settings through
`/v1/admin/*`: Zitadel's sign-in methods, identity providers and mail
server, who holds `system_admin`, Grafana's alerts and their recipients,
and Temporal's namespace and workflows. See
[the admin API guide](deployment/admin-api.md).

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

### Sign-up (`/v1/signup`)

Public, off unless turned on (`SWARMFORGE_SIGNUP_ENABLED`,
`app/api/signup.py`, [the guide](deployment/signup.md)). `GET /v1/signup`
says what's offered; `POST /v1/signup` creates an individual's account
(in the org `SWARMFORGE_SIGNUP_INDIVIDUALS_ORG_ID`, no role: the API
treats its people as belonging to no org, `auth.home_org`) or a new org
(the main project granted to it with admin, editor and viewer, the person
its first admin), and has Zitadel email the invitation. An address that
already has an account gets the same 202 and nothing happens. Needs email
mode, both service accounts, and the terms and privacy addresses.

Bot protection (`app/api/signup_guard.py`), in this order on each POST:
a proof-of-work answer to a puzzle from `GET /v1/signup/challenge`
(ALTCHA scheme: SHA-256(salt + number) = challenge, HMAC-SHA-256
signature with a key derived from the secrets key ring, expiry in the
salt; spent once, table `used_signup_challenges`), an optional Turnstile
or reCAPTCHA token verified server-side, the email domain (built-in
disposable list `app/api/data/disposable_domains.txt`,
`SWARMFORGE_SIGNUP_BLOCKED_DOMAINS`, `SWARMFORGE_SIGNUP_ALLOWED_DOMAINS`),
then limits counted in `signup_attempts` (migration 0016: per caller
address and server per hour, per email address per day, per domain per
hour; email and address stored only as keyed hashes). Refused attempts
only add to `swarmforge_signups_total`. A loop in the API's lifespan
(`SWARMFORGE_SIGNUP_SWEEP_MINUTES`) deletes sign-ups still in Zitadel
state `initial` after `SWARMFORGE_SIGNUP_UNVERIFIED_HOURS`, the org with
them unless someone else joined it (audit `signup.expired`). Grafana rule
`swarmforge-signup-burst`.

### Org members (`/v1/members`)

An org's admins manage who is in it, and with which role, through the
API instead of Zitadel's console. Zitadel stays the source of truth:
each call is made in Zitadel by a service account
(app/api/zitadel_members.py), so the console and the API always agree.

| Call | What it does in Zitadel |
| --- | --- |
| `GET /v1/members` | Lists the users of the caller's org who hold a role on the SwarmForge project, with their role |
| `POST /v1/members/invitations` `{email, role, given_name?, family_name?}` | Creates the user in the caller's org (no password) and gives them the role, then sends an invitation; an existing user of the same org just gets the role. An email that belongs to a user of another org is refused (409) |
| `PATCH /v1/members/{user_id}` `{role}` | Changes the role |
| `GET /v1/members/without-access` | Lists human users of the caller's org with no role on the project, such as someone the org's own directory created on first sign-in (role `none`) |
| `POST /v1/members/without-access/{user_id}` `{role}` | Gives one of them a role; anyone not on that list is 404. Audited as `member.give_access` |
| `POST /v1/members/{user_id}/handover` `{your_role: editor\|viewer}` | Makes that member an admin, then gives the caller `your_role`. The new admin is set first, so a failure in between leaves two admins rather than none. Handing over to yourself is 409 |
| `DELETE /v1/members/{user_id}` | Takes away their access (the role assignment). `?delete_user=true` also deletes their Zitadel user, only if it belongs to the caller's org |
| `POST /v1/members/{user_id}/invitation` | Sends the invitation again |

All need `admin` and act only on the caller's org. The last admin can't
be demoted or removed (409). A user with no org has no members (409).
A change reaches a member with their next token: a token they hold
keeps its old roles until it expires or they sign in again. Every
change, and every refusal, is in the audit log (`member.*`).

**Invitations.** `SWARMFORGE_MEMBER_INVITES=email` has Zitadel email
the invitation through its mail server; [the email guide](deployment/email.md)
sets one up (a free Gmail account works) for the dev stack,
`./install.sh` and Helm, which use `link` until it is set up and then
switch to `email` (the setting's own default). `link` sends no mail: the invite
call returns `invite_link` for the admin to pass on. The emailed link
opens Zitadel's own invite page and `link` opens Zitadel's hosted login
(`/ui/v2/login/verify`); `SWARMFORGE_ZITADEL_INVITE_URL` points either
elsewhere. `SWARMFORGE_ZITADEL_PUBLIC_URL` is Zitadel's address as
browsers reach it when that differs from the issuer (the dev stack's
issuer is `localhost`; `dev_stack_up.sh` sets it to the LAN address or
domain it was given): links then open Zitadel's invite page
(`/ui/login/user/invite`) there.

**Setup.** The API needs a Zitadel service account with the instance
role `IAM_USER_MANAGER` and a Personal Access Token for it:

```bash
ZITADEL_SEED_PAT=<instance admin token> python -m deploy.ensure_members_account \
    --out .swarmforge-dev/zitadel-members/members.pat --world-readable
```

`./install.sh` and the Helm chart do this themselves and keep the token
valid; see [the members guide](deployment/members.md). The dev stack
mounts that folder into the API and reads the token on every call, so
no restart is needed. Elsewhere, set
`SWARMFORGE_ZITADEL_API_TOKEN_PATH` to the token file and
`SWARMFORGE_ZITADEL_API_URL` to where the API reaches Zitadel. Without
a token, `/v1/members` answers 501 and members are managed in Zitadel's
console as before. The project is found by name
(`SWARMFORGE_ZITADEL_PROJECT_NAME`, default "SwarmForge Studio API") or
by `SWARMFORGE_ZITADEL_PROJECT_ID`, and may be owned by the org or
granted to it.

Still only in Zitadel's console: the invitation mail's text,
sign-in methods and MFA rules, and creating a new org.

### An organization's own sign-in (`/v1/org/identity`)

| Endpoint | What it does |
| --- | --- |
| `GET /v1/org/identity` | The org (id, name, primary domain), its sign-in settings, its own providers (no secrets), the deployment's shared ones, and `sign_in_scope` (`urn:zitadel:iam:org:id:<org id>`) |
| `POST /v1/org/identity/providers/ldap` | Adds an LDAP directory (servers, base DN, bind account, filters, attributes, optional CA) and puts it on the org's login page |
| `POST /v1/org/identity/providers/oidc` | Adds an OpenID Connect provider (issuer, client id and secret, scopes; PKCE on) the same way |
| `POST /v1/org/identity/providers/{id}/test` | LDAP with `{username, password}`: signs in as that person through the directory without creating anything. OIDC with no body: checks that Zitadel reaches the provider |
| `DELETE /v1/org/identity/providers/{id}` | Removes one of the org's own providers (never a shared one or another org's) |
| `PATCH /v1/org/identity/login` `{password_login?, external_login?, mfa_required?}` | Changes the org's own sign-in settings (the first change copies the deployment's). Turning off passwords needs a provider on the page and the caller's account linked to one (else 409) |
| `DELETE /v1/org/identity/login` | Back to the deployment's settings |

All need `admin` in the caller's own org, signed in (an admin API key
may only read), and use the Zitadel admin service account
(`SWARMFORGE_ZITADEL_ADMIN_TOKEN_PATH`; 501 without it). Every call is
scoped to the caller's org (`x-zitadel-orgid`). Providers don't link
existing accounts automatically; new people start with no role. Audit
actions: `org.identity.*`. Guide: [deployment/org-sign-in.md](deployment/org-sign-in.md).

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
- `SWARMFORGE_PLATFORM_ORG_ID` — the org whose `system_admin` grants
  count (empty: `SWARMFORGE_UNLIMITED_ORG_ID`; neither: nobody is a
  system administrator, and the API logs a warning).
- `SWARMFORGE_GRAFANA_URL`, `SWARMFORGE_TEMPORAL_UI_URL` — the system
  tools' public addresses, linked from `/admin/deployment` for system
  administrators (the installer sets them).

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
has to be set before creating or reading one; since Phase 5 a rotatable
key ring (`SWARMFORGE_SECRETS_KEYS`) can be used instead, see
[Key management](security/key-management.md).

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

## Personal service connections (`app/integrations`; Phase 8)

Phase 4's connections belong to an **org** (one shared bot token, set up
by an admin). Phase 8 adds connections that belong to **one user**: any
signed-in user can link their own Slack or Confluence account with a
standard OAuth "Connect to X" flow, and from then on swarm runs *they*
start can use that service as them, and updates from it collect in
their own inbox.

**Who can connect.** Every route below needs a valid token and nothing
more: no org role. A user with no role in their org can connect, and so
can a user whose token carries no org at all — `app/api/auth.py` gives
such a user a personal scope (`org_id = "personal:<sub>"`) and no roles,
so every org-scoped, role-checked endpoint still refuses them.
Connections are keyed by the user's Zitadel `sub`, not by org, so
another user (even an admin of the same org) can neither see nor use
them; a request for someone else's connection answers 404.

**The flow** (there's no UI yet, so "the button" is two API calls a
frontend makes):

1. `POST /v1/me/integrations/{provider}/connect` with an optional
   `{"redirect_after": "https://app.example.com/settings"}` returns
   `{"authorize_url": ...}`. Send the browser there.
2. The user approves on Slack's / Atlassian's own consent screen, and the
   service redirects the browser to
   `GET /v1/integrations/{provider}/callback?code=...&state=...`. The
   `state` is random, single-use, stored only as a hash, and expires
   after `SWARMFORGE_OAUTH_STATE_TTL_SECONDS` (default 600). The API
   exchanges the code for tokens and holds them (encrypted with
   `SWARMFORGE_SECRETS_KEY`) under a one-time `confirm_token`, then
   either redirects to `redirect_after` with
   `?integration=slack&status=confirm&confirm_token=...` (or
   `status=error&error=...`) or, with no `redirect_after`, answers JSON.
   `redirect_after` must be on the API's own address
   (`SWARMFORGE_PUBLIC_BASE_URL`, or what a system admin set on the
   Integrations page) or an origin listed in
   `SWARMFORGE_INTEGRATION_REDIRECT_ALLOWLIST` (plus the page's own list),
   so the callback can't be used as an open redirect. Otherwise the answer
   is 400 with a detail that starts `return address not allowed:`.
3. The frontend, signed in as the same user, sends
   `POST /v1/me/integrations/confirm {"confirm_token": ...}` and the
   connection is saved. This step binds the approval to the person who
   started it: without it, someone could start a connect, send the
   consent link to a colleague, and end up with the colleague's Slack
   account linked to their own user. The token is single-use and only
   works for the user who started the connect.

Other routes:

| Route | What it does |
| --- | --- |
| `GET /v1/integrations/providers` | Every provider, whether the server has it configured, whether the caller has connected it, and its tool names |
| `GET /v1/me/integrations` | The caller's connections (never any token) |
| `DELETE /v1/me/integrations/{id}` | Disconnect: revokes the token at the service where it can (best-effort) and deletes it |
| `POST /v1/me/integrations/{id}/sync` | Pull recent activity, for services that can't push (Confluence) |
| `GET /v1/me/updates?provider=&limit=&offset=` | The caller's updates inbox, newest first; total in `X-Total-Count` like the other list endpoints |
| `POST /v1/integrations/slack/events` | Slack's Events API endpoint (signed by the Slack app's signing secret) |

The signed-in routes count against the caller's API rate limit like
every other `/v1` route (a user with no org counts against their
personal scope); the callback and the Slack events route count against
the webhook limit, per path. Note that every Slack event shares one
path, so on a busy Slack workspace `SWARMFORGE_WEBHOOK_RATE_LIMIT_PER_MINUTE`
may need raising — Slack retries an event that gets a 429.

Reconnecting a service replaces its stored tokens; there's one
connection per user per service for now. Tokens that expire (Atlassian's
last about an hour) are refreshed automatically shortly before use.

### Providers

| Provider | Acts as | Tools | Updates |
| --- | --- | --- | --- |
| Slack | The user's own *user token* (OAuth v2, `user_scope` only) | `slack_post_message`, `slack_list_channels`, `slack_read_channel`, `slack_read_thread`, `slack_search_messages` | Pushed: the Slack app's Events API subscription delivers events to `/v1/integrations/slack/events`; each lands in the inbox of the connected user it's addressed to (duplicates from Slack's retries are dropped) |
| Confluence (Atlassian Cloud) | The user, via Atlassian OAuth 2.0 (3LO) with `offline_access` | `confluence_search`, `confluence_get_page`, `confluence_create_page`, `confluence_update_page`, `confluence_list_spaces` | Pulled: `sync` asks Confluence (CQL) for content the user watches, is mentioned in or contributed to that changed since the last sync. Atlassian doesn't let 3LO apps register Confluence webhooks |

### Using connected services in a run

An agent's `tool_names` can name connected-service tools alongside
ordinary registered tools:

- `"slack_post_message"` — one tool by name;
- `"connected:confluence"` — every tool of that service;
- `"connected:*"` — every tool of every service the run's owner has
  connected (none connected is fine).

The run's owner is the user who called `POST /v1/swarms/{id}/runs`. Only
their user id travels in the Temporal workflow input
(`SwarmWorkflowInput.owner_user_id`); the activity reads and, if needed,
refreshes their tokens from the database itself, so tokens never sit in
Temporal's history. The worker therefore needs
`SWARMFORGE_DATABASE_URL` and the secrets key ring (and the OAuth
client settings below, to refresh tokens). A run that asks for a service
its owner hasn't connected, or whose connection has expired, fails at
once without retrying, with a message saying what to connect. A run
with no owner (started by an inbound webhook) can't use these tools.

### Configuration

| Variable | Meaning |
| --- | --- |
| `SWARMFORGE_PUBLIC_BASE_URL` | The API's public URL. Each provider's redirect URI is `{this}/v1/integrations/{provider}/callback`; register it in the provider's app settings. `./install.sh` and the chart set it (`api.publicBaseUrl` overrides it in the chart); empty means `http://localhost:8000`. A system admin's value on the Integrations page (table `integration_settings`, migration 0020) wins |
| `SWARMFORGE_INTEGRATION_REDIRECT_ALLOWLIST` | JSON list of origins the browser may return to, e.g. `["https://app.example.com"]` |
| `SWARMFORGE_SLACK_CLIENT_ID`, `SWARMFORGE_SLACK_CLIENT_SECRET` | The platform's Slack app (OAuth & Permissions → add the user token scopes listed in `app/integrations/slack.py`) |
| `SWARMFORGE_SLACK_SIGNING_SECRET` | The same Slack app's signing secret, for its Events API (Event Subscriptions → request URL `{public base}/v1/integrations/slack/events`, subscribe to *events on behalf of users*, e.g. `message.im`, `message.channels`) |
| `SWARMFORGE_ATLASSIAN_CLIENT_ID`, `SWARMFORGE_ATLASSIAN_CLIENT_SECRET` | The platform's Atlassian OAuth 2.0 (3LO) app, with the Confluence scopes listed in `app/integrations/confluence.py` |

A provider whose client id/secret isn't set shows `"configured": false`
and its connect route answers 503.

### Adding a provider

Subclass `IntegrationProvider` (`app/integrations/base.py`): its
consent URL, code exchange (returning tokens plus who the account is),
optional refresh/revoke, the tools it offers, and optionally
`fetch_updates` for pull-based updates. Add the class to
`PROVIDER_CLASSES` in `app/integrations/registry.py`. The API, token
storage and refresh, tool resolution and the updates inbox need no
change. Push-based updates need a small route of their own for that
service's signature scheme, like `slack_events`.

## Security & compliance (`app/security`; Phase 5)

The full write-up, including what isn't covered, is in
[docs/security](security/README.md). In short:

- **Key ring and rotation**: `SWARMFORGE_SECRETS_KEYS` (primary first)
  or `SWARMFORGE_SECRETS_KEYS_FILE` replaces the single key, which still
  works. `python -m app.security.secrets_cli status` and `rotate
  [--dry-run]` show and re-encrypt stored credentials.
  [Key management](security/key-management.md).
- **Redaction**: the API and worker install a log record factory that
  scrubs token shapes and `key=value` secrets from every log line
  (`app/security/redaction.py`).
- **Audit log**: `audit_events`, append-only on Postgres, hash-chained
  per org. `GET /v1/audit/events`, `GET /v1/audit/verify` (admin),
  `GET /v1/me/audit/events` (any user). [Audit log](security/audit-log.md).
- **Tool policy**: `GET/PUT/DELETE /v1/security/tool-policy` (read:
  viewer, change: admin) with `allowed_tools`, `denied_tools`,
  `denied_permissions`, `max_timeout_seconds`, `max_output_chars`,
  `allowed_hosts`.
  Checked at swarm creation (403), run start (403) and in the worker
  (non-retryable failure). [Tool execution](security/tool-execution.md).
- **Tool sandboxing**: every call has a timeout and an output cap;
  plugin tools run in a child process with a scrubbed environment and
  resource limits, locked down by the kernel (Landlock and seccomp) to
  their own call directory inside a private directory per organization
  or personal user, with no sockets except a per-call HTTPS proxy to
  allowed public hosts for tools that declare `network`. Check a host
  with `python -m app.security.sandbox_check`.

### Configuration

| Setting | Default | Meaning |
| --- | --- | --- |
| `SWARMFORGE_SECRETS_KEYS` | unset | Key ring, comma or newline separated, primary first |
| `SWARMFORGE_SECRETS_KEYS_FILE` | unset | File with one key per line, used when the above is unset |
| `SWARMFORGE_TOOL_TIMEOUT_SECONDS` | `60` | Longest a tool call may run |
| `SWARMFORGE_TOOL_MAX_OUTPUT_CHARS` | `20000` | Longest tool output passed back to the model |
| `SWARMFORGE_TOOL_MEMORY_MB` | `1024` | Address-space limit for isolated tools |
| `SWARMFORGE_TOOL_ENV_PASSTHROUGH` | empty | Comma-separated environment variables isolated tools may see |
| `SWARMFORGE_PLUGIN_TOOL_ISOLATION` | `subprocess` | `in_process` runs plugin tools inside the worker, as before Phase 5 (ignored in strict sandbox mode) |
| `SWARMFORGE_TOOL_SANDBOX` | `strict` | Kernel sandbox for isolated tools: `strict`, `best_effort` or `off` |
| `SWARMFORGE_TOOL_WORKSPACE_ROOT` | `<temp>/swarmforge-tools` | Where per-tenant, per-call working directories are created |
| `SWARMFORGE_TOOL_SANDBOX_READ_PATHS` | empty | Extra paths isolated tools may read, comma-separated |
| `SWARMFORGE_TOOL_EGRESS_ALLOWED_HOSTS` | `*` | Hosts tools with `network` may reach (`*`, names, `*.example.com`) |
| `SWARMFORGE_TOOL_EGRESS_ALLOWED_PORTS` | `443` | Ports they may reach |
| `SWARMFORGE_TOOL_EGRESS_ALLOW_PRIVATE_NETWORKS` | `false` | Allow private address ranges (never loopback or link-local) |
| `SWARMFORGE_SECURITY_HEADERS` | `true` | Adds security response headers |
| `SWARMFORGE_HSTS_MAX_AGE_SECONDS` | `0` | Sends `Strict-Transport-Security` when above 0; set it only behind TLS |

The tool settings apply to the worker; the header settings to the API.
Run `alembic upgrade head` to create the audit and tool-policy tables.
