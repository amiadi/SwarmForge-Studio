# SwarmForge Studio — Roadmap

Status: draft, pending direction/stack confirmation. This repo is currently a
minimal "Hello World" scaffold. The phases below take it toward a multi-tenant
SaaS platform for building and coordinating multi-agent swarms.

## Phase 0 — Foundations (this PR)
- Packaging (`pyproject.toml`), dependency management
- Lint (`ruff`) and type checking (`mypy`)
- Test runner (`pytest`) with coverage
- CI (GitHub Actions): lint + type check + test on every PR

## Phase 1 — Agent orchestration core
- Decided: LangGraph (agent graph/logic) + Temporal (durable execution).
- 1a (done): BYOK + BYOS LLM provider layer (`app/providers`). BYOK
  (bring your own API key) routes through litellm, covering every frontier
  vendor. BYOS (bring your own subscription) exists only for OpenAI, via its
  documented "Sign in with ChatGPT" plan-usage OAuth flow
  (`app/subscriptions/openai_chatgpt.py`) — Anthropic's terms forbid
  third-party use of Claude.ai/Claude Code subscription tokens, and Google
  has no equivalent for Gemini Advanced, so BYOK is the only option for
  those two.
- 1b (done): configurable N-agent LangGraph pipeline (`app/agents/graph.py`,
  `app/agents/spec.py`). Any number of `AgentSpec`s run in sequence, each
  seeing the task plus every prior agent's output; a failed agent call
  stops the run with `error` set instead of crashing and losing the steps
  already done. Each agent can carry its own `tools` (`app/tools/`,
  `app/agents/turn.py`): a bounded tool-calling loop runs the model, executes
  any tool calls it requests, and feeds the results back, up to
  `max_tool_rounds`. Tool calling works through BYOK (litellm), local
  models, and the OpenAI BYOS Responses-API path (1a), which maps tools and
  calls onto the Responses API's own `function_call` /
  `function_call_output` items.
- 1c (done, self-hosted only — Ami's call, no Temporal Cloud for now): a
  Temporal counterpart to the same pipeline (`app/durable/`). Each agent's
  turn is a retried Temporal activity (`activities.py`) that calls the same
  `run_agent_turn` tool-calling loop the LangGraph path uses, so both
  executors share one implementation of "run an agent, including its tool
  calls." The workflow (`workflows.py`) survives a worker crash/restart.
  `docker-compose.temporal.yml` runs a local dev Temporal server + UI;
  `app/durable/worker.py` is the worker entry point.
  - Workflow input describes agents as `SwarmAgentConfig` (name, model,
    prompt, `tool_names`), not `AgentSpec` directly: Temporal has to
    serialize workflow input, and a `ToolSpec`'s handler is a Python
    callable that can't cross that boundary. The activity resolves each
    name against a worker-local tool registry (`app/tools/registry.py`) —
    register a tool there before starting the worker.
  - Trade-off, stated plainly: a whole agent turn (every model call and
    every tool call in it) runs inside one activity, so a failure partway
    through a multi-round tool-calling turn retries the whole turn, not
    just the failed round. Splitting each round into its own activity would
    fix that at the cost of a more complex workflow — left for later if it
    matters in practice.
  - Still not fully "the same executor": the Temporal workflow doesn't call
    the LangGraph graph itself, it's a separate implementation of the same
    shape that now shares the tool-calling loop.
  - Done: `app/durable/client.py`'s `submit_swarm_run` starts a
    `SwarmWorkflow` run on the shared task queue and awaits its result —
    the worker-only half of 1c (nothing previously submitted a real run).
- 1d (done): dynamic/supervisor-style routing for the LangGraph graph
  (`app/agents/spec.py`'s `AgentSpec.router`, `app/agents/graph.py`). An
  agent can set `router(state) -> next_agent_name | None` to jump to any
  other agent (not just the next one in sequence) or loop back, instead of
  always handing off positionally; `build_swarm_graph`'s new `max_steps`
  (default 50) bounds total agent turns so a routing bug or an
  intentionally cyclic graph can't run forever — hitting it is reported as
  an `error`, same as an agent failure.
  - Now also on the Temporal side: `SwarmAgentConfig.router_name` names a
    routing callable registered with `app.agents.register_router` (the
    same registry pattern as `tool_names`/`register_tool`, for the same
    reason — a Python callable can't cross the workflow/activity
    serialization boundary). A new activity, `resolve_route`
    (`app/durable/activities.py`), resolves the name and calls it with a
    state dict built to match `app.agents.state.SwarmState`'s shape
    exactly, so **one router function, registered once, works unchanged on
    both executors** — write it against `SwarmState` for the LangGraph
    graph, register it by name for the Temporal workflow.
    `SwarmWorkflowInput.max_steps` (default 50) bounds Temporal runs the
    same way. `SwarmWorkflow.run` was rewritten from a `for` loop over
    `input.agents` to a `while current_name is not None` loop driven by
    routing decisions, matching the LangGraph graph's control flow.

## Phase 2 — API / SaaS layer (done)
- HTTP API (FastAPI, `app/api/`) wrapping the orchestration core.
  Versioned under `/v1`: `POST/GET /v1/swarms`, `POST/GET
  /v1/swarms/{id}/runs`, `GET /v1/runs/{id}`.
- Persistence: Postgres (`app/api/models.py`, Alembic migrations in
  `migrations/`) for swarm definitions and run records.
- Job queue: reused self-hosted Temporal (already decided in Phase 1c)
  instead of standing up Redis/Celery for the same job — starting a run
  only submits the workflow and returns; status/result sync from
  Temporal happens lazily on `GET /v1/runs/{id}`, not via a background
  poller (a natural next step if callers need push updates instead of
  polling).
- A run's credential is accepted on the request that starts it and never
  persisted, matching the provider layer's existing no-stored-credentials
  rule.
- Not done: GraphQL (REST only, by choice — no stated need for it yet).

## Phase 3 — Auth & multi-tenancy (done)
- Self-hosted auth: [Zitadel](https://zitadel.com) (Ami's call, matching
  the self-hosted-Temporal decision in Phase 1c rather than an external
  vendor). `app/api/auth.py` verifies Zitadel-issued OIDC access tokens
  (JWKS signature check); the API never handles a password or issues a
  token itself.
- Org model: Zitadel's own **Organization** is the tenant boundary (no
  separate org table of ours) — a token's
  `urn:zitadel:iam:user:resourceowner:id` claim names it. `org_id` on
  `swarm_definitions`/`runs` (migration `0002_org_scoping`) scopes every
  query; a resource in another org 404s rather than 403s, so its
  existence isn't leaked.
- RBAC: three roles — `admin` > `editor` > `viewer` — as a Zitadel
  Project's own roles, assigned to users via Project role grants.
  Enforced per-endpoint in `app/api/routers/*`.
- Deployed as containerized microservices: `Dockerfile` (api/worker
  targets) + a unified `docker-compose.yml` bringing up Postgres
  (shared across this app/Temporal/Zitadel, one container), Temporal,
  Zitadel (+ its login-v2 UI service), the API, and the worker — one
  `docker compose up` for the whole stack, per Ami's requirement that
  deploy/maintenance stay simple.
- Verified against the real deployed stack: the actual browser login
  flow (password auth through Zitadel's login UI, back to its console),
  a real Project/roles/role-grant created through it, and the
  auth/RBAC/org-isolation logic covered by automated tests signing and
  verifying real JWTs (fake JWKS lookup only, no live Zitadel needed for
  the test suite).

## Phase 4 — Integrations (done)
- Connector framework: an org-scoped, encrypted-at-rest `Connection`
  (`app/api/models.py`, `app/api/secrets.py`) for a GitHub token, a
  Slack bot token, or a webhook — a deliberately different rule than an
  LLM run credential (never stored), since the platform itself uses a
  connector credential later, unattended. `POST/GET/DELETE
  /v1/connections` manage them.
- GitHub (`app/connectors/github.py`): create issues/comments, read
  files, via a stored token; `POST /v1/webhooks/github/{id}` verifies
  GitHub's `X-Hub-Signature-256` and can trigger a run on
  `pull_request` opened/reopened.
- Slack (`app/connectors/slack.py`): post messages via a stored bot
  token; `POST /v1/webhooks/slack/{id}` verifies Slack's signature,
  starts a run from a slash command, and posts the result back once it
  finishes.
- Generic webhooks (`app/connectors/webhooks.py`): a per-connection
  bearer token (only its hash stored) triggers a run from anything else
  (`POST /v1/webhooks/trigger/{token}`); every run completion delivers
  to the org's configured callback URL, best-effort.
- Tool SDK (`app/tools/plugins.py`): a separately pip-installed package
  declares a `swarmforge.tools` entry point; `app/durable/worker.py`
  discovers and registers every one automatically — no core-repo change
  needed to add a third-party tool.
- Default free-tier LLM connectors (Qwen/GLM/OpenRouter): added as a
  fourth credential kind, `"platform"` — **not** free for every org,
  by design. Each org still brings its own key for these providers
  (`kind="api_key"`, same as any BYOK vendor) unless it's the one org
  named in `SWARMFORGE_UNLIMITED_ORG_ID`, which gets the platform's own
  key instead (`SWARMFORGE_PLATFORM_API_KEYS`). Scoped this way because
  a shared platform key would pool every org's usage against one
  provider-side rate limit, and some providers' terms restrict serving
  third-party traffic through one account's key — worth re-verifying
  current terms/limits before leaning on this further.
- A fully-provisioned environment out of the box
  (`deploy/seed_admin_org.py`): creates a Zitadel org, the
  "SwarmForge Studio API" project with its three roles, and an admin
  user (defaults set in the script) holding the
  `admin` role — with a freshly generated, one-time-shown password
  (never hardcoded, never stored), required to change on first login.
  Verified against a real, freshly bootstrapped Zitadel instance: the
  script's own API calls, and a real browser login as the seeded user.

## Phase 5 — Security & compliance (done)
Details and the known limits are in [docs/security](docs/security/README.md).

- Secrets management (`app/api/secrets.py`, `app/security/secrets_cli.py`):
  stored credentials are encrypted with a *key ring*
  (`SWARMFORGE_SECRETS_KEYS` or a keys file) instead of one key, so a
  key can be rotated without downtime; `python -m
  app.security.secrets_cli status|rotate` reports which key each stored
  value uses and re-encrypts everything under the new one. The key
  source is pluggable (`set_key_provider`) for a secrets manager.
- Redaction (`app/security/redaction.py`): log records in the API and
  the worker, tool error messages and audit details are scrubbed of
  common token shapes and `key=value` secrets.
- Audit logging (`app/security/audit.py`, migration `0005`): an
  append-only table (a Postgres trigger refuses UPDATE/DELETE/TRUNCATE)
  with a per-org SHA-256 hash chain. Swarm and run creation, connector
  and personal-connection changes, webhook runs and bad signatures,
  tool-policy changes, role refusals, audit reads and key rotation are
  recorded. `GET /v1/audit/events` and `GET /v1/audit/verify` for org
  admins, `GET /v1/me/audit/events` for everyone.
- Least-privilege tool execution (`app/security/tool_policy.py`,
  `sandbox.py`): an org tool policy (`/v1/security/tool-policy`) of
  allowed/denied tool patterns, denied permissions and lower limits,
  enforced at swarm creation, at run start and in the worker (the
  policy is snapshotted into each run). Tools declare `permissions`;
  every call has a timeout and an output cap; plugin tools run in a
  child process with a scrubbed environment, a private temp directory
  and resource limits.
- Kernel sandbox and tenant separation for isolated tools
  (`kernel_sandbox.py`, `egress.py`): Landlock and seccomp limit each
  call to its own working directory (inside a private directory per
  organization or personal user) and block other files, `/proc`,
  other processes and all sockets; tools that declare `network` reach
  only public hosts on the platform's and the org's `allowed_hosts`
  lists through a per-call HTTPS proxy. Strict mode (the default)
  refuses isolated tools on hosts that can't enforce this;
  `python -m app.security.sandbox_check` reports what a host supports.
- Hardening: security response headers (and optional HSTS), a non-root
  container image, and a read-only, capability-free, `no-new-privileges`
  setup for the API and worker in `docker-compose.yml`.
- SOC 2 groundwork: threat model, data inventory and flow, key-rotation
  runbook, audit-log guide and a Trust Services Criteria mapping that
  separates what the product provides from what an operator must run
  (`docs/security/`), plus `SECURITY.md` for private vulnerability
  reports. This is groundwork, not a compliance claim.
- Encrypting Temporal payloads — done (Phase 7 prep, migration 0006):
  every payload the API and worker hand to Temporal is encrypted with
  the key ring (`app/durable/codec.py`), and model keys can be saved
  once per org or personal user (`/v1/model-credentials`, vLLM and other
  self-hosted servers included), so a run carries only the saved key's
  id and the worker decrypts it inside the activity.
- Left for later:
  - VM-level isolation for hostile tools (gVisor/Firecracker/a
    container per call), and a worker network policy in the Helm
    chart. The kernel sandbox needs Linux 6.7+ for network rules and a
    container runtime that allows Landlock and seccomp.
  - Secrets-manager adapters (Vault, cloud KMS), retention and deletion
    jobs, and auditing failed sign-ins (Zitadel keeps those). Code and
    image scanning are done in Phase 6.

## Phase 6 — CI/CD & observability (done)
- Containerization and deployment — done: `./install.sh`
  (`installer/`, `deploy/compose/`, `deploy/helm/swarmforge/`,
  `docs/deployment/README.md`).
  - Detects Docker, Docker Swarm, k3s and any Kubernetes context; offers
    to install k3s or Docker (with consent) when there's none.
  - Guided questions with recommended answers, or fully unattended from
    an answers file (one settings source for every target). DNS: your
    domain or the system's own CoreDNS for a private zone. TLS: your
    certificate, Let's Encrypt, or the system's own CA. Postgres: bundled
    or yours.
  - Pre-flight checks (OS, resources, free ports, registry access, route
    clashes) stop before any change. Nothing outside the stack is changed
    without consent: own network/namespace, no host DNS or firewall
    changes.
  - Same images everywhere: one compose file set for Docker and Swarm, a
    Helm chart for k3s/Kubernetes, ready for Argo CD (`install.sh render`).
    k3s is the recommended production target.
  - Generated secrets, migrations, HTTPS health checks, idempotent
    re-runs and rollback to the last healthy configuration (on
    Kubernetes, `helm rollback` to the last good revision, after the
    failing pods' logs are saved).
  - The Zitadel seed is automatic on a fresh install: Zitadel creates a
    one-day instance-owner token on first start and the installer runs
    `deploy/seed_admin_org.py` with it once.
  - CI (`.github/workflows/deploy.yml`): shellcheck, helm lint/template,
    and full installs on compose, Swarm and k3d on every relevant pull
    request. `.github/workflows/images.yml` publishes images to GHCR on
    a version tag or by hand.
- Temporal off the deprecated `auto-setup` image — done: the official
  `temporalio/server` image, with the schema created and upgraded by a
  one-time `temporalio/admin-tools` job and the `default` namespace
  registered once the server is up (compose, Swarm and the Helm chart).
- Observability — done (`app/observability/`,
  `docs/observability/README.md`).
  - Structured logs: one JSON object per line on stdout, with the request
    id and the trace and span ids, secrets redacted; shipped to Loki.
  - Tracing with OpenTelemetry: API requests (FastAPI), database calls
    (SQLAlchemy), Temporal workflows and activities, each agent turn,
    model call and tool call; stored in Tempo.
  - Metrics: HTTP (OpenTelemetry semantic conventions), runs, agent turns,
    model calls, tokens, tool calls, rate-limit refusals, audit writes,
    plus the Temporal SDK's and the Temporal server's own metrics. Stored
    in Prometheus, which receives OTLP directly (no collector to run).
  - Grafana on its own hostname (`grafana.<domain>`) through the same
    HTTPS entry point, with Prometheus, Loki and Tempo connected (log →
    trace → log links), three dashboards (service health; runs, agents and
    models; Temporal) generated by `scripts/grafana_dashboards.py`, and ten
    alert rules.
  - Deployed by `./install.sh` on every target (compose, Swarm, k3s,
    Kubernetes): on by default, one question for the Grafana hostname and
    one for retention (14 days by default), its own volumes, no extra host
    ports, nothing sent outside the stack.
  - Privacy: no prompts, model output, tool arguments or results,
    credentials, query strings or webhook tokens in any telemetry; bounded
    metric labels. Covered by `tests/test_observability.py`.
- CI/CD — done.
  - `deploy.yml`: shellcheck, helm lint/template (incl. monitoring off),
    dashboards checked against their generator, and full installs on
    compose, Swarm and k3d that also check Grafana, its data sources,
    dashboards and alert rules, and that real metrics, logs and traces
    arrive (`scripts/check_observability.sh`).
  - `security.yml`: CodeQL (Python and the workflows), pip-audit, and
    Trivy on the api and worker images and on the Dockerfile, Helm chart
    and compose files, results in the Security tab; weekly as well.
  - `images.yml`: images with build provenance and an SBOM; on a version
    tag the Helm chart is also published to GHCR as an OCI chart.
- Left for later: multi-node Swarm with shared storage, a highly available monitoring setup, read-only root
  filesystems for the Temporal, Zitadel and app containers (flagged by
  Trivy), and the development `docker-compose.yml` still uses
  `auto-setup` and has no monitoring.

## Phase 7 — Productization
- Goal: one web interface where a user or an org sets up everything,
  and where system administrators also run the deployment itself
  (Zitadel, Temporal, Grafana and the rest) without switching between
  tools that each have their own login.
- Done toward it:
  - A separate `system_admin` role, counted only in the platform org,
    for the deployment settings (`/v1/deployment/*`); org admins can't
    change or remove a system administrator.
  - One sign-in for Grafana and a new Temporal UI deployment
    (`docs/deployment/sso.md`): both go through Zitadel and let in only
    system administrators, on compose, Swarm, k3s/Kubernetes and Helm,
    checked end to end in CI (`scripts/check_sso.sh`).
  - Zitadel upgraded to v4.22.0 (fixes a critical Login V2 sign-in
    bypass, CVE-2026-140412).
  - The system admin API (`/v1/admin/*`, `docs/deployment/admin-api.md`):
    Zitadel's sign-in settings, identity providers and mail; granting
    system administrators (who then reach Grafana and the Temporal UI with
    no installer run); Grafana's health, alerts and alert recipients;
    Temporal's namespace and workflows. Its Zitadel and Grafana service
    accounts are set up by the installer and Helm, checked in CI.
  - The web interface, first part (`web/`, served by the API at `/app/`,
    `docs/manual/11-web-interface.md`): Zitadel sign-in with its own
    public application (set up by the installer and Helm), personal and
    organization spaces, swarms, runs with live steps and stopping,
    model keys, personal connections, and the account security page;
    Hebrew and English, light and dark, phone layout.
  - The web interface's organization pages: members and invitations
    (invite by mail or link, change a role, send again, remove),
    handing over the admin role (`POST /v1/members/{id}/handover`, the
    new admin first so an org always has one), the tool policy, the
    audit log with filters and its chain check, and adding and removing
    the org's GitHub, Slack and webhook connections. Checked on
    installs by `scripts/check_web.sh`.
  - Picking an agent's model from the list a saved Ollama or vLLM
    server offers (`GET /v1/model-credentials/{id}/models`), and run
    results shown formatted, each block in its own direction.
  - Scheduled runs (`/v1/swarms/{id}/schedules`): once, daily, chosen
    weekdays, monthly or cron, in any time zone, kept by Temporal
    Schedules; pause, resume, run now; a firing is skipped while the
    last run is still going. Checked against a real Temporal in CI and
    on the test install.
  - Email tools for agents (`email_send`, `email_list`, `email_read`)
    with one mailbox per org or personal space (`/v1/mail-account`, the
    web interface's Mail page): sending only to an allowed list of
    addresses and domains, reading read-only, every send in the audit
    log. Tested against simulated mail servers.
  - Personal API keys (`/v1/api-keys`, the Account page): a key acts as
    its owner in one space with a role no higher than theirs, expires
    (90 days by default, at most 365), is shown once and stored only as
    a hash, and can't manage keys, members, the account's sign-in or
    the system. Org admins see and revoke every key in the org; lowering
    a member's role or removing them revokes their keys above it.
    Checked on installs by `scripts/check_web.sh`.
  - Long agent turns: each swarm sets how long one agent turn may take
    (`turn_timeout_seconds`, migration 0022), within a maximum the
    operator sets; heartbeats give a dead worker's turn to another one
    within about a minute, and a local model server no longer gets a
    slow request three times.
- Next in stage 3: teams and per-swarm permissions; a real
  On-Prem install on the test host; an
  organization's own identity system (Entra ID, ADFS, LDAP) set by its
  admin; sign-up and onboarding (no payment).
- Later: billing/metering, usage dashboards and quotas per team, a
  notice when a run fails, exporting and deleting a user's or an org's
  data, an accessibility (WCAG) check of the interface, developer docs
  portal.

## Phase 8 — Personal connections to third-party services (first slice done)
Added at Ami's request and built ahead of Phases 5–7: every user — in an
org or not — can connect their *own* accounts on services like Slack and
Confluence with a simple "Connect to X" flow, and those services then
become part of how the platform works for that user: their tools in the
swarm runs the user starts, and the services' updates in the user's own
inbox. Phase 4's org-level `Connection` (an admin-configured shared bot)
stays as it is; this is a separate, per-person layer.

- Done (this slice):
  - Provider abstraction (`app/integrations/base.py`, `registry.py`):
    a new service is one `IntegrationProvider` subclass — consent URL,
    code exchange, refresh/revoke, the tools it offers, and optionally a
    pull of recent activity. API, storage, refresh, tool resolution and
    the inbox are provider-agnostic.
  - OAuth "Connect to X" API (`app/api/routers/integrations.py`):
    `POST /v1/me/integrations/{provider}/connect` returns the service's
    consent URL; `GET /v1/integrations/{provider}/callback` finishes it
    and optionally redirects back to an allow-listed frontend page;
    `POST /v1/me/integrations/confirm` saves it, only for the user who
    started it (stops someone linking a colleague's account to their own
    user by sending them the consent link). Single-use, hashed, expiring
    `state` and confirm token. Rate-limited and paged like the other
    `/v1` routes (the same limiter and `limit`/`offset` paging). List, disconnect (with
    best-effort revoke), and a provider list showing what the server has
    configured and what the user has connected. Needs a signed-in user
    only, no org role; a token with no org gets a personal scope and no
    roles (`app/api/auth.py`).
  - Storage (`app/integrations/models.py`, migration `0004`): one
    connection per user per service, keyed by Zitadel `sub`, tokens
    encrypted with `SWARMFORGE_SECRETS_KEY`; automatic refresh before
    expiry (Atlassian's rotating refresh tokens included).
  - Slack (user token, acting as the user): post, list channels/DMs,
    read a channel or thread, search. Updates pushed through the Slack
    app's Events API (`POST /v1/integrations/slack/events`), routed to
    the right user's inbox, deduplicated.
  - Confluence (Atlassian OAuth 2.0 3LO): search (text or CQL), read,
    create and update pages, list spaces. Updates pulled on request
    (`POST /v1/me/integrations/{id}/sync`): content the user watches,
    is mentioned in or contributed to — Atlassian doesn't allow 3LO
    apps to register Confluence webhooks.
  - Runs: an agent's `tool_names` can include `slack_post_message`,
    `connected:confluence` or `connected:*`. Only the starting user's id
    goes into the Temporal workflow input (`owner_user_id`); the
    activity reads and refreshes that user's tokens itself, so tokens
    never enter Temporal history. Missing/expired connections fail the
    run immediately, without retries.
  - Tested against mocked Slack/Atlassian HTTP (request shapes, token
    handling, isolation between users, signatures, dedupe). Slack,
    Confluence and Jira were also connected by hand with real accounts
    in December 2026.
- Left for next slices:
  - Done since: the web interface's Connections page ("Connect"
    buttons, connected accounts, updates); see Phase 7.
  - Scheduled background sync for pull-based services (a Temporal
    schedule per connection) instead of on-request `sync`; and acting on
    updates — letting a user say "when X happens in Slack, run swarm Y".
  - More providers: Jira (shares the Atlassian app), Google Drive /
    Calendar, Microsoft Teams / Outlook, GitHub as the user, Notion,
    Linear.
  - Several accounts of the same service per user (e.g. two Slack
    workspaces, several Confluence sites — only the first site is used
    today); org-level policy to allow/deny which services members may
    connect; Slack's token rotation, PKCE where providers support it.
  - A rate-limit key for Slack events that's finer than "the whole
    path" (today every user's Slack events share one webhook bucket).

Each phase after Phase 1 depends on the orchestration-core decision — confirm
that before large builds start there.
