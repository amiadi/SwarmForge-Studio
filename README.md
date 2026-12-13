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
- **Extensible.** Give agents tools they can call, and ship new tools as ordinary pip packages, with no changes to the core.

## What you can do with it today

- **Define a swarm** of any number of agents, each with its own model, instructions and tools.
- **Run agents in order, or let them decide.** By default each agent sees the task plus everything earlier agents produced and hands off to the next. An agent can also *route*: jump to any other agent or loop back (for example, "send it back to the writer until the reviewer approves"), with a step limit so a loop can never run forever.
- **Let agents use tools.** An agent can call functions you provide, see the results and keep going, up to a set number of rounds. This works with API-key and self-hosted models; the ChatGPT-subscription path doesn't support tool calls yet.
- **Run it two ways:** in-process with LangGraph for quick experiments, or durably on Temporal for production. Routing logic you write once works unchanged on both.
- **Use it over HTTP** through a versioned REST API (`/v1/swarms`, `/v1/runs`, `/v1/connections`, `/v1/webhooks/...`) secured with OIDC tokens.
- **Trigger and report** from GitHub (on pull request opened/reopened), Slack (slash command in, result posted back), inbound webhooks, and outbound callbacks when a run finishes.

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

A run's model credentials are passed with the request and are never stored. Connector credentials (GitHub and Slack tokens, webhook secrets) are stored encrypted, because the platform needs them later to react on its own.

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
| API | http://localhost:8000 (health check: `/healthz`) |
| Temporal UI | http://localhost:8080 |
| Zitadel console | http://localhost:8081 |
| Zitadel login UI | http://localhost:3001 |

`docker-compose.yml` is meant for local development (plain-text default passwords, no TLS). To get a ready-to-use organisation, project, roles and admin user in Zitadel, follow [Auth & multi-tenancy](docs/technical-reference.md#auth--multi-tenancy-appapiauthpy) in the technical reference, which also covers the `deploy/seed_admin_org.py` script that automates most of it.

## The platform owner account (`amiadi`)

SwarmForge has one special account built in: the platform owner, username **`AMIADI`** (**amiadi29@gmail.com**), the project's maintainer.

**How it is created.** `deploy/seed_admin_org.py` sets up a ready-to-use environment in Zitadel. Run with no options, it creates the "SwarmForge Platform" organisation, the "SwarmForge Studio API" project with its `admin`, `editor` and `viewer` roles, and this account as the organisation's `admin`. The password is generated on the spot, printed once, never stored, and must be changed at first login. To set up your own deployment with your own admin instead, pass `--user-email` and `--username` (see the [technical reference](docs/technical-reference.md#a-ready-to-use-environment-out-of-the-box)).

**What makes it special.** Normally every organisation brings its own API key for each model provider. The owner's organisation can instead use the platform's own keys for three providers with free tiers: Qwen (`qwencloud`), GLM (`zai`) and OpenRouter (`openrouter`). A run asks for this by sending a credential of kind `platform`. Any other organisation that tries gets a `403` and must bring its own key, as with any other provider.

**Good to know:**
- The privilege belongs to the **organisation**, not to the person. Every member of that organisation gets it, and nothing in the code checks the username or email.
- It is off until the operator turns it on, by setting `SWARMFORGE_UNLIMITED_ORG_ID` to the organisation id the seed script prints, and `SWARMFORGE_PLATFORM_API_KEYS` to the actual keys (for example `{"qwencloud": "sk-..."}`).
- Only one organisation can hold it at a time. This is deliberate: the free tiers' rate limits would otherwise be shared by every organisation on the platform, and some providers restrict serving other people's traffic through one account's key.
- "Unlimited" means the organisation doesn't need its own keys for these providers. The providers' own rate limits and terms still apply.

## Project status and roadmap

| Phase | What it covers | Status |
| --- | --- | --- |
| 0. Foundations | Packaging, lint, type checking, tests, CI on every pull request | ✅ Done |
| 1. Orchestration core | Model providers, LangGraph swarms, tool calling, Temporal durable runs, dynamic routing | ✅ Done |
| 2. API layer | FastAPI REST API, Postgres storage, Temporal as the job queue | ✅ Done |
| 3. Auth & multi-tenancy | Self-hosted Zitadel, organisation isolation, admin/editor/viewer roles, full Docker Compose stack | ✅ Done |
| 4. Integrations | GitHub, Slack and webhook connectors, encrypted connector secrets, pip-installable tool plugins | ✅ Done |
| 5. Security & compliance | Secrets management, audit logging, sandboxed execution, SOC 2 groundwork | 🔜 Next |
| 6. CI/CD & observability | Deployment target, structured logging, tracing, metrics | 🔜 Planned |
| 7. Productization | Billing and metering, usage dashboards, developer docs portal, onboarding | 🔜 Planned |

The full plan, with the reasoning and trade-offs behind each decision, is in [ROADMAP.md](ROADMAP.md).

## Get involved

SwarmForge is at the stage where a single contributor can shape a whole part of the platform. Security, observability, a user interface, more connectors, more tools, better docs: most of the road ahead is still open.

Ways to help:

- **Try it and tell us what broke.** Run the quick start and [open an issue](https://github.com/amiadi/SwarmForge-Studio/issues) with anything confusing, missing or wrong.
- **Pick up a roadmap item.** Phases 5–7 in [ROADMAP.md](ROADMAP.md) are open. Open an issue first to discuss your approach.
- **Build a tool plugin.** Agents can use tools from any separately installed package; see [Integrations](docs/technical-reference.md#integrations-appconnectors-apptoolspluginspy-phase-4) for the `swarmforge.tools` entry point.
- **Add a connector.** GitHub, Slack and webhooks exist today; `app/connectors/` shows the pattern.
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
| `migrations/` | Alembic database migrations |
| `deploy/` | Postgres init script and Zitadel seeding script |
| `tests/` | Test suite |
| `docs/technical-reference.md` | In-depth reference for every layer and setting |

## Learn more

- [Technical reference](docs/technical-reference.md): providers and credential types, orchestration internals, API endpoints, auth setup and configuration, connectors and plugins.
- [Roadmap](ROADMAP.md): what's done, what's next, and why.

## License

The package metadata (`pyproject.toml`) declares the MIT license.
