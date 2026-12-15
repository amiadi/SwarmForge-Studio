# SwarmForge Studio

**Build teams of AI agents that work together, and run them reliably, on your own infrastructure, with any model you choose.**

One AI model answering one prompt is useful. A *team* of specialised agents, where one plans, one researches, one writes and one reviews, handing work to each other until the job is done, is far more capable. SwarmForge Studio is an open-source platform for building and running these multi-agent teams ("swarms") the way real software should run: durably, securely, for many organisations at once, and without locking you into a single AI vendor.

> **Status:** early and moving fast. The backend engine, HTTP API, authentication and first integrations are built and tested. There is no graphical interface yet. This is a great moment to get involved and help shape what comes next.

---

## Why SwarmForge?

- **Any model, your choice.** Bring your own API key for any provider that [litellm](https://github.com/BerriAI/litellm) supports (Anthropic, OpenAI, OpenRouter, Qwen, GLM and many more), sign in with a ChatGPT subscription, or point it at models you host yourself (vLLM, Ollama, LM Studio, llama.cpp). Each agent in a swarm can use a different model, so a cheaper model can triage while a stronger one does the heavy lifting.
- **Runs survive crashes.** Swarm runs can execute on [Temporal](https://temporal.io), so if a worker crashes or restarts mid-run, the run picks up where it left off instead of starting over.
- **Self-hosted by design.** Temporal, Postgres and the identity provider ([Zitadel](https://zitadel.com)) all run on your own machines. One `docker compose up` brings up the whole stack.
- **Built for teams and organisations.** Every swarm and run belongs to an organisation, organisations can't see each other's data, and users get `admin`, `editor` or `viewer` roles.
- **Connected to where work happens.** A swarm can start from a GitHub pull request, a Slack slash command or any webhook, and report results back.
- **Each person brings their own tools.** Any user can click "Connect to Slack" or "Connect to Confluence" and their swarms can then read, search and post there as them, with updates from those services collected in their own inbox.
- **Extensible.** Give agents tools they can call, and ship new tools as ordinary pip packages, with no changes to the core.
- **Security you can show an auditor.** Stored credentials are encrypted with rotatable keys, security-relevant actions go to a tamper-evident audit log, org admins decide which tools agents may use, and third-party tools run in a separate, resource-limited process. See [docs/security](docs/security/README.md).

## What you can do with it today

- **Define a swarm** of any number of agents, each with its own model, instructions and tools.
- **Run agents in order, or let them decide.** By default each agent sees the task plus everything earlier agents produced and hands off to the next. An agent can also *route*: jump to any other agent or loop back (for example, "send it back to the writer until the reviewer approves"), with a step limit so a loop can never run forever.
- **Let agents use tools.** An agent can call functions you provide, see the results and keep going, up to a set number of rounds. This works with API-key, self-hosted and ChatGPT-subscription models alike.
- **Run it two ways:** in-process with LangGraph for quick experiments, or durably on Temporal for production. Routing logic you write once works unchanged on both.
- **Use it over HTTP** through a versioned REST API (`/v1/swarms`, `/v1/runs`, `/v1/connections`, `/v1/webhooks/...`) secured with OIDC tokens.
- **Trigger and report** from GitHub (on pull request opened/reopened), Slack (slash command in, result posted back), inbound webhooks, and outbound callbacks when a run finishes.
- **Connect personal accounts** (`/v1/me/integrations`): every user, in an organisation or not, can link their own Slack and Confluence accounts through the services' own sign-in pages. Agents in the runs they start get tools for those services, and a personal updates inbox collects Slack events and recent Confluence activity. See [Personal service connections](docs/technical-reference.md#personal-service-connections-appintegrations-phase-8).

## How it works

```mermaid
flowchart LR
    subgraph Triggers
        U[Your app or script]
        GH[GitHub pull request]
        SL[Slack slash command]
        WH[Inbound webhook]
    end

    U -->|REST + bearer token| API
    GH --> API
    SL --> API
    WH --> API

    API[SwarmForge API<br/>FastAPI] -->|verify token, org and role| Z[Zitadel<br/>identity]
    API -->|swarms, runs, connections| PG[(Postgres)]
    API -->|start run| T[Temporal<br/>durable execution]
    T --> W[Worker]

    subgraph Swarm["A swarm run"]
        A1[Agent: planner] --> A2[Agent: researcher] --> A3[Agent: writer]
        A3 -.->|router can loop back| A2
    end

    W --> Swarm
    Swarm -->|any model| M[Cloud APIs, ChatGPT subscription<br/>or self-hosted models]
    Swarm -->|tool calls| TL[Tools and plugins]
    W -->|result| CB[Slack reply or<br/>outbound webhook]
```

In plain words: something asks for a run (your code, a pull request, a Slack command). The API checks who is asking and which organisation they belong to, saves the request, and hands the run to Temporal. A worker then runs the agents one after another (or wherever the routing sends them), each calling its own model and tools. If a worker dies, Temporal resumes the run. When it finishes, the result is stored and, if configured, sent back to Slack or to your callback URL.

Model keys can be saved once per organisation (or per user without one), encrypted, including the address of a self-hosted server such as vLLM or Ollama; a run then needs no key at all and uses the saved default, or names a saved key. A run can still pass a key with the request instead, which is never stored. Either way the key never shows in Temporal: a saved key travels only as its id, and everything handed to Temporal is encrypted. Connector credentials (GitHub and Slack tokens, webhook secrets) are stored encrypted too, because the platform needs them later to react on its own.

## Quick start

You need Python 3.10+ and, for the full stack, Docker.

### 1. Get the code and run the tests

```bash
git clone https://github.com/amiadi/SwarmForge-Studio.git
cd SwarmForge-Studio
pip install -e ".[dev]"

ruff check .   # lint
mypy app       # type check
pytest         # tests
```

### 2. Try a swarm in a few lines of Python

The in-process LangGraph runner needs nothing but a model credential:

```python
from app.agents import AgentSpec, build_swarm_graph
from app.providers import ApiKeyCredential

agents = [
    AgentSpec(name="planner", model="openai/gpt-5-mini",
              system_prompt="Break the task into clear steps."),
    AgentSpec(name="writer", model="openai/gpt-5",
              system_prompt="Follow the plan and write the final answer."),
]

graph = build_swarm_graph(ApiKeyCredential(api_key="sk-..."), agents)
state = graph.invoke({
    "task": "Write a one-page onboarding guide for new contributors.",
    "steps": [], "result": "", "error": None, "step_count": 0, "next_node": "",
})
print(state["error"] or state["result"])
```

All agents in one graph share a credential, and each `model` is a litellm `vendor/model` string. To use a model you host yourself, swap in `LocalCredential(api_base="http://localhost:8000/v1")` with `model="openai/<model-name>"` for an OpenAI-compatible server such as vLLM, or `ollama/<model>` for Ollama.

### 3. Run the whole platform

```bash
docker compose up -d --build
docker compose run --rm api alembic upgrade head   # once, after first startup
```

This starts Postgres, Temporal, Zitadel (with its login UI), the API and a worker:

| Service | Address |
| --- | --- |
| API | http://localhost:8000 (liveness: `/healthz`, readiness incl. Postgres and Temporal: `/readyz`) |
| Temporal UI | http://localhost:8080 |
| Zitadel console | http://localhost:8081 |
| Zitadel login UI (Login v2, optional) | http://localhost:3001 |

`docker-compose.yml` is meant for local development (plain-text default passwords, no TLS). To get a ready-to-use organisation, project, roles and admin user in Zitadel, follow [Auth & multi-tenancy](docs/technical-reference.md#auth--multi-tenancy-appapiauthpy) in the technical reference, which also covers the `deploy/seed_admin_org.py` script that automates most of it.

Plain `docker compose up -d` only ever works from `localhost` on the machine running Docker — Zitadel resolves itself by the exact host a request used, so a browser on another machine on your network gets "Instance not found", and tokens obtained via one host are only accepted by the API if that's the host it's currently configured for.

**To reach the stack from `localhost` *and* a LAN IP (or several), all at once, API calls included**, bring it up with `scripts/dev_stack_up.sh` instead:

```bash
./scripts/dev_stack_up.sh 192.168.1.50
```

This registers each address you give it with Zitadel (a quick, automatic restart per address — see the script's own header for why that's needed) and starts everything else trusting all of them, so `http://localhost:8081` and `http://192.168.1.50:8081` (and the API on 8000, Temporal UI on 8080) all work interchangeably, from any machine on the network, with no manual restart juggling. Running it again later with a different address adds that one too, without losing the ones already registered.

Setting `SWARMFORGE_EXTERNAL_HOST` by hand and running `docker compose up -d` directly still works for picking exactly one non-default address (what every address used to require); `SWARMFORGE_ZITADEL_EXTRA_ISSUERS` (comma-separated `http://host:8081` values) is what makes the API trust more than one issuer, which `dev_stack_up.sh` sets for you.

That setting (and the login client id, and the system key env below) only lasts for the shell session that set it — a later plain `docker compose up -d` from a fresh shell drops it, and `/admin/deployment` starts returning `401` for the addresses that fell off the trusted list. Put whichever of these you rely on regularly in a local `.env` file (gitignored) next to `docker-compose.yml`, which Compose loads automatically, instead of re-exporting them by hand each time.

`GET /v1/deployment/settings` (system administrators only; also at `/admin/deployment` as a small page) reports which addresses the running API currently trusts, from any of them — no more pasting a token by hand: the page's "Log in" button is a real OIDC client (Authorization Code + PKCE, registered by `deploy/ensure_login_app.py`) that signs you in and loads the page itself. See [`docs/integration/sample-login-app.md`](docs/integration/sample-login-app.md) if you want to log a person into your own client the same way — that app doubles as a template for exactly this.

For scripting or CI, where there's no browser to click "Log in" in, `./scripts/get_admin_token.sh [host]` runs the same kind of OIDC sign-in (device authorization, this time) from the terminal and prints an access token to use with `curl` or `httpie` directly.

**To add another address later, live, with no restart at all** (instead of re-running `dev_stack_up.sh`), generate a Zitadel System API keypair once:

```bash
./scripts/zitadel_system_key.sh
# export the two lines it prints, then bring the stack up (or back up)
```

This signs every request as a dedicated Zitadel system user with a private key — never a password, and never a human admin's credential — and both the admin page and `POST /v1/deployment/domains` (admin role) use it to register a new domain with the running Zitadel instance and start trusting it immediately, persisted across restarts. See `app/api/zitadel_system.py`'s docstring for the full design and why it's scoped this way. Without that key configured, both of these still work exactly as before (read-only, pointing at `dev_stack_up.sh` instead) — this is an additive, opt-in capability, not a requirement.

If you ran this stack before this change, an already-initialized Zitadel instance may still force absolute Login v2 redirects to one old host. Clear that once with `curl -X DELETE http://<host>:8081/v2/features/instance -H "Authorization: Bearer <an instance-admin token>"`.

A real public domain (TLS, one canonical hostname) is still a separate, later step — see the installer's `dns.mode: internal`/`existing` below, which is the production path this dev-only multi-address support doesn't attempt to replace.

### 4. Deploy it on a server

```bash
./install.sh
```

The installer finds what the host already runs (Docker, Docker Swarm, k3s or a Kubernetes cluster), asks only what it can't work out itself (DNS, TLS certificate, Postgres), checks the host before changing anything, deploys the whole stack behind HTTPS, checks its health, and creates the first organization and admin. It can also provide its own private DNS zone and certificate authority without touching your network's DNS or firewall, and run fully unattended from an answers file. Monitoring comes with it: Grafana at its own address, showing metrics (Prometheus), logs (Loki) and traces (Tempo), with ready dashboards and alerts. System administrators sign in to Grafana and the Temporal UI with the same SwarmForge account they use everywhere else, and nobody else gets in. See the [deployment guide](docs/deployment/README.md), the [monitoring guide](docs/observability/README.md) and the [single sign-on guide](docs/deployment/sso.md).

## Project status and roadmap

| Phase | What it covers | Status |
| --- | --- | --- |
| 0. Foundations | Packaging, lint, type checking, tests, CI on every pull request | ✅ Done |
| 1. Orchestration core | Model providers, LangGraph swarms, tool calling, Temporal durable runs, dynamic routing | ✅ Done |
| 2. API layer | FastAPI REST API, Postgres storage, Temporal as the job queue | ✅ Done |
| 3. Auth & multi-tenancy | Self-hosted Zitadel, organisation isolation, admin/editor/viewer roles, full Docker Compose stack | ✅ Done |
| 4. Integrations | GitHub, Slack and webhook connectors, encrypted connector secrets, pip-installable tool plugins | ✅ Done |
| 5. Security & compliance | Rotatable encryption keys, tamper-evident audit log, org tool policies, sandboxed plugin tools, SOC 2 groundwork | ✅ Done |
| 6. CI/CD & observability | Automatic installer for Docker, Swarm, k3s and Kubernetes; logs, traces and metrics in Grafana (Prometheus, Loki, Tempo) with dashboards and alerts; code and image scanning | ✅ Done |
| 7. Productization | Billing and metering, usage dashboards, developer docs portal, onboarding | 🔜 Planned |
| 8. Personal connections | "Connect to Slack / Confluence" for every user, their tools in their runs, an updates inbox | 🚧 First slice done |

The full plan, with the reasoning and trade-offs behind each decision, is in [ROADMAP.md](ROADMAP.md).

## Get involved

SwarmForge is at the stage where a single contributor can shape a whole part of the platform. A user interface, more connectors, more tools, better docs: most of the road ahead is still open.

Ways to help:

- **Try it and tell us what broke.** Run the quick start and [open an issue](https://github.com/amiadi/SwarmForge-Studio/issues) with anything confusing, missing or wrong.
- **Pick up a roadmap item.** Phases 6 and 7 in [ROADMAP.md](ROADMAP.md) are open, and so are the security items Phase 5 left for later. Open an issue first to discuss your approach.
- **Build a tool plugin.** Agents can use tools from any separately installed package; see [Integrations](docs/technical-reference.md#integrations-appconnectors-apptoolspluginspy-phase-4) for the `swarmforge.tools` entry point.
- **Add a connector.** GitHub, Slack and webhooks exist today; `app/connectors/` shows the pattern.
- **Add a personal-connection provider.** Slack and Confluence exist today; a new service is one class in `app/integrations/` (Jira, Google Drive, GitHub as the user and Microsoft Teams are natural next ones).
- **Improve the docs.** If something took you too long to understand, it's worth a pull request.

To contribute code: fork the repository, create a branch, make your change with tests, make sure `ruff check .`, `mypy app` and `pytest` pass (CI runs them on Python 3.10 and 3.12 for every pull request), and open a pull request describing what changed and why.

## Repository map

| Path | What's inside |
| --- | --- |
| `app/providers/`, `app/subscriptions/` | Model access: API keys, ChatGPT subscription sign-in, self-hosted models |
| `app/agents/` | Agent definitions, the LangGraph swarm, routing, the tool-calling loop |
| `app/durable/` | Temporal workflow, activities, worker and client |
| `app/tools/` | Tool definitions, registry and plugin discovery |
| `app/api/` | FastAPI app, auth, database models, encrypted secrets, routes |
| `app/connectors/` | GitHub, Slack and webhook connectors |
| `app/integrations/` | Personal "Connect to X" connections (Slack, Confluence), their tools and updates |
| `app/security/` | Audit log, tool policies, tool sandboxing, log redaction, key rotation tool |
| `migrations/` | Alembic database migrations |
| `install.sh`, `installer/` | The installer: host detection, guided questions, pre-flight checks, deploy, health check, rollback |
| `deploy/` | Production compose files and Helm chart, Postgres init script, Zitadel org/admin and login-app seeding scripts |
| `tests/` | Test suite |
| `docs/technical-reference.md` | In-depth reference for every layer and setting |

## Learn more

- [Technical reference](docs/technical-reference.md): providers and credential types, orchestration internals, API endpoints, auth setup and configuration, connectors and plugins, personal service connections.
- [Sample login app](docs/integration/sample-login-app.md): the Authorization Code + PKCE flow `/admin/deployment`'s "Log in" button uses, as a template for logging a person into your own client.
- [Deployment](docs/deployment/README.md): installing on Docker, Docker Swarm, k3s or Kubernetes, DNS and TLS options, answers file, limits.
- [One sign-in for the system tools](docs/deployment/sso.md): system administrators, and how Grafana and the Temporal UI sign in through Zitadel.
- [The system admin API](docs/deployment/admin-api.md): one API for the deployment's settings in Zitadel, Grafana and Temporal.
- [Monitoring](docs/observability/README.md): Grafana, the dashboards and alerts, retention, and what telemetry never records.
- [Security](docs/security/README.md): threat model, data inventory, key rotation, audit log, tool execution controls and a SOC 2 control mapping. To report a vulnerability, see [SECURITY.md](SECURITY.md).
- [Roadmap](ROADMAP.md): what's done, what's next, and why.

## License

MIT. See [LICENSE](LICENSE).
