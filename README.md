# SwarmForge Studio

**Build teams of AI agents that work together, and run them reliably, on your own infrastructure, with any model you choose.**

One AI model answering one prompt is useful. A *team* of specialised agents, where one plans, one researches, one writes and one reviews, handing work to each other until the job is done, is far more capable. SwarmForge Studio is an open-source platform for building and running these multi-agent teams ("swarms") the way real software should run: durably, securely, for many organisations at once, and without locking you into a single AI vendor.

> **Status:** early and moving fast. The engine, the REST API, sign-in and organisations, integrations, security controls, an installer for Docker, Docker Swarm, k3s and Kubernetes, built-in monitoring, an API for running the deployment itself, and a **web interface for users and organisations** (swarms, runs, schedules, model keys, connections, mail, members, tool policy, audit log) are built and tested. The goal is one web interface where a user or an organisation sets up everything, and where system administrators also run the whole deployment (sign-in, workflows, monitoring) without switching between tools; the admin area inside it is next. This is a great moment to get involved and help shape what comes next.

---

## Why SwarmForge?

- **Any model, your choice.** Bring your own API key for any provider that [litellm](https://github.com/BerriAI/litellm) supports (Anthropic, OpenAI, OpenRouter, Qwen, GLM and many more), sign in with a ChatGPT subscription, or point it at models you host yourself (vLLM, Ollama, LM Studio, llama.cpp). Each agent in a swarm can use a different model, so a cheaper model can triage while a stronger one does the heavy lifting.
- **Runs survive crashes.** Swarm runs can execute on [Temporal](https://temporal.io), so if a worker crashes or restarts mid-run, the run picks up where it left off instead of starting over.
- **Self-hosted by design.** Temporal, Postgres and the identity provider ([Zitadel](https://zitadel.com)) all run on your own machines. One command, `./install.sh`, deploys the whole stack on Docker, Docker Swarm, k3s or Kubernetes, behind HTTPS, with monitoring.
- **Built for teams and organisations.** Every swarm and run belongs to an organisation, organisations can't see each other's data, and users get `admin`, `editor` or `viewer` roles. Org admins invite and manage their own members, and invitations can go out by email.
- **One place to run the deployment.** System administrators manage sign-in methods, email, alerts, workflows and who else is a system administrator through one API, and open Grafana and the Temporal UI with the same SwarmForge sign-in. Putting this into the web interface's admin area is next.
- **Connected to where work happens.** A swarm can start from a GitHub pull request, a Slack slash command or any webhook, and report results back.
- **Each person brings their own tools.** Any user can click "Connect to Slack" or "Connect to Confluence" and their swarms can then read, search and post there as them, with updates from those services collected in their own inbox.
- **Extensible.** Give agents tools they can call, and ship new tools as ordinary pip packages, with no changes to the core.
- **Security you can show an auditor.** Stored credentials are encrypted with rotatable keys, security-relevant actions go to a tamper-evident audit log, org admins decide which tools agents may use, and third-party tools run in a separate, resource-limited process. See [docs/security](docs/security/README.md).

## What you can do with it today

- **Work in a web interface** at `/app`, in Hebrew or English: personal space and organisations, swarms, runs, model keys, connections, personal API keys, members and invitations, tool policy and the audit log. See [chapter 11 of the manual](docs/manual/11-web-interface.md).
- **Define a swarm** of any number of agents, each with its own model, instructions and tools. With a saved Ollama or vLLM server, an agent's model is picked from the list of models that server offers right now.
- **Run agents in order, or let them decide.** By default each agent sees the task plus everything earlier agents produced and hands off to the next. An agent can also *route*: jump to any other agent or loop back (for example, "send it back to the writer until the reviewer approves"), with a step limit so a loop can never run forever.
- **Let agents use tools.** An agent can call functions you provide, see the results and keep going, up to a set number of rounds. This works with API-key, self-hosted and ChatGPT-subscription models alike.
- **Run it two ways:** in-process with LangGraph for quick experiments, or durably on Temporal for production. Routing logic you write once works unchanged on both.
- **Save model keys once.** An organisation saves its API keys, or the address of its own vLLM or Ollama server, encrypted; runs then need no key at all.
- **Watch runs live.** Follow every agent step, model reply and tool call of a run as it happens (Server-Sent Events), or read the whole timeline afterwards. Results and model answers are shown formatted, each paragraph right to left or left to right by its own language.
- **Run swarms on a schedule.** Once, every day, on chosen days of the week, every month, or by a cron expression, in any time zone, with pause, resume and "run now". Temporal keeps the timing, and a firing is skipped while the previous run is still going.
- **Let agents send and read email.** An organisation saves one mailbox (SMTP and IMAP, password encrypted); agents get `email_send`, `email_list` and `email_read`. Mail goes only to an allowed list of addresses and domains, reading never changes the mailbox, and every send is in the audit log.
- **Edit swarms safely.** Change a swarm while others work on it: versions stop two people from overwriting each other, and each run records the version it ran.
- **Manage members.** Org admins invite people, change roles and remove members through the API, with emailed invitations once a mail server is set up.
- **Call the API from scripts with personal API keys.** Anyone can make a key on their account page: it acts as them in one space with a role no higher than theirs, expires (90 days by default), is shown once and stored only as a hash. A key can't manage keys, members or the system, and org admins can see and revoke every key in the org.
- **Run the deployment.** System administrators use `/v1/admin/*` for Zitadel's sign-in settings and identity providers, the mail server, Grafana's alerts and their recipients, and Temporal's namespace and workflows.
- **Use it over HTTP** through a versioned REST API (`/v1/swarms`, `/v1/swarms/{id}/schedules`, `/v1/runs`, `/v1/model-credentials`, `/v1/mail-account`, `/v1/members`, `/v1/api-keys`, `/v1/connections`, `/v1/admin/...`) secured with OIDC tokens or personal API keys. Every endpoint and field is in the interactive reference at `/docs` on the API.
- **Trigger and report** from GitHub (on pull request opened/reopened), Slack (slash command in, result posted back), inbound webhooks, and outbound callbacks when a run finishes.
- **Connect personal accounts** (`/v1/me/integrations`): every user, in an organisation or not, can link their own Slack and Confluence accounts through the services' own sign-in pages. Agents in the runs they start get tools for those services, and a personal updates inbox collects Slack events and recent Confluence activity. See [Personal service connections](docs/technical-reference.md#personal-service-connections-appintegrations-phase-8).

## What it looks like

The web interface at `/app/` (stage 3 of the roadmap), in Hebrew and English, on a computer and a phone. These are screenshots of a real installation with sample data; the full set is in [the manual's web interface chapter](docs/manual/11-web-interface.md#screenshots).

| Home | Editing a swarm |
| --- | --- |
| ![Home page in Hebrew](docs/screenshots/02-home-he.png) | ![Editing a swarm's agents](docs/screenshots/06-swarm-edit-he.png) |
| **Home, in English** | **Account security** |
| ![Home page in English](docs/screenshots/12-home-en.png) | ![Account page with sign-in methods and signed-in places](docs/screenshots/11-account-he.png) |

<p align="center"><img src="docs/screenshots/15-home-phone-he.png" alt="Home page on a phone" width="260"></p>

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

### 3. Run the whole platform on one machine

For development and evaluation:

```bash
./scripts/dev_stack_up.sh                 # or: ./scripts/dev_stack_up.sh 192.168.1.50
```

This starts Postgres, Temporal, Zitadel (with its login UI), the API and a worker, runs the database migrations and generates an encryption key for stored secrets. Give it the machine's LAN address or a host name to reach the stack from other machines too.

| Service | Address |
| --- | --- |
| API | http://localhost:8000 (liveness: `/healthz`, readiness incl. Postgres and Temporal: `/readyz`, interactive reference: `/docs`) |
| Temporal UI | http://localhost:8080 |
| Zitadel console | http://localhost:8081 |
| Zitadel login UI | http://localhost:3001 |

The development stack has plain-text default passwords, no TLS and no monitoring: never expose it. Creating the first organisation and admin, getting a token for the API, and the optional parts (member management, invitation emails, the system admin API) are in [the operations manual, chapter 4](docs/manual/04-dev-stack.md).

### 4. Deploy it on a server

```bash
./install.sh
```

The installer finds what the host already runs (Docker, Docker Swarm, k3s or a Kubernetes cluster), asks only what it can't work out itself (DNS, TLS certificate, Postgres), checks the host before changing anything, deploys the whole stack behind HTTPS, checks its health, and creates the first organisation and admin. It can also provide its own private DNS zone and certificate authority without touching your network's DNS or firewall, and run fully unattended from an answers file. Monitoring comes with it: Grafana at its own address, showing metrics (Prometheus), logs (Loki) and traces (Tempo), with ready dashboards and alerts. System administrators sign in to Grafana and the Temporal UI with the same SwarmForge account they use everywhere else, and nobody else gets in.

Start with [the operations manual](docs/manual/README.md): planning, installing, configuring, administering, maintaining and testing a deployment, step by step. The [deployment guide](docs/deployment/README.md) is the installer's full reference.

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
| 7. Productization | One web interface for users, organisations and system administrators; billing and metering, usage dashboards, developer docs portal, onboarding | 🚧 In progress: system administrator role, one sign-in for Grafana and the Temporal UI, and the system admin API are done; the web interface is next |
| 8. Personal connections | "Connect to Slack / Confluence" for every user, their tools in their runs, an updates inbox | 🚧 First slice done |

Since Phase 6, saved and encrypted model keys (vLLM and Ollama included), encryption of everything handed to Temporal, live run events, swarm editing, member management, emailed invitations, the web interface for users and organisations, picking local models from a list, scheduled runs, email tools and personal API keys have also landed.

The full plan, with the reasoning and trade-offs behind each decision, is in [ROADMAP.md](ROADMAP.md).

## Get involved

SwarmForge is at the stage where a single contributor can shape a whole part of the platform. The web interface's admin area, more connectors, more tools, better docs: most of the road ahead is still open.

Ways to help:

- **Try it and tell us what broke.** Run the quick start and [open an issue](https://github.com/amiadi/SwarmForge-Studio/issues) with anything confusing, missing or wrong.
- **Pick up a roadmap item.** Phase 7 in [ROADMAP.md](ROADMAP.md) is open, and so are the next slices of Phase 8. Open an issue first to discuss your approach.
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
| `app/admin/` | The system admin API's clients for Zitadel, Grafana and Temporal |
| `app/observability/` | Metrics, logs and traces (OpenTelemetry) |
| `app/connectors/` | GitHub, Slack and webhook connectors |
| `app/integrations/` | Personal "Connect to X" connections (Slack, Confluence), their tools and updates |
| `app/security/` | Audit log, tool policies, tool sandboxing, log redaction, key rotation tool |
| `migrations/` | Alembic database migrations |
| `install.sh`, `installer/` | The installer: host detection, guided questions, pre-flight checks, deploy, health check, rollback |
| `deploy/` | Production compose files and Helm chart, Postgres init script, and the Zitadel and Grafana setup scripts (first org and admin, login app, service accounts, mail server, one sign-in for the system tools) |
| `scripts/` | Development stack, token and mail helpers, Grafana dashboards, and the checks CI runs after an install |
| `tests/` | Test suite |
| `docs/manual/` | The operations manual: deploying, configuring, administering, maintaining and testing |
| `docs/technical-reference.md` | In-depth reference for every layer and setting |

## Learn more

- [Operations manual](docs/manual/README.md): deploying, configuring, administering, maintaining and testing a SwarmForge installation, with what's still to come marked TBD.
- [Technical reference](docs/technical-reference.md): providers and credential types, orchestration internals, API endpoints, auth setup and configuration, connectors and plugins, personal service connections.
- [Sample login app](docs/integration/sample-login-app.md): the Authorization Code + PKCE flow `/admin/deployment`'s "Log in" button uses, as a template for logging a person into your own client.
- [Deployment](docs/deployment/README.md): installing on Docker, Docker Swarm, k3s or Kubernetes, DNS and TLS options, answers file, limits.
- [Member management](docs/deployment/members.md) and [invitation emails](docs/deployment/email.md): the service account behind `/v1/members`, and sending invitations through Gmail or any mail server.
- [An organization's own sign-in](docs/deployment/org-sign-in.md): an org admin connects the org's directory (LDAP, such as Active Directory), OpenID Connect or SAML provider, tries it, and can turn off passwords.
- [Sign-up](docs/deployment/signup.md): people create their own account, alone or with a new organization (off unless turned on).
- [One sign-in for the system tools](docs/deployment/sso.md): system administrators, and how Grafana and the Temporal UI sign in through Zitadel.
- [The system admin API](docs/deployment/admin-api.md): one API for the deployment's settings in Zitadel, Grafana and Temporal.
- [Monitoring](docs/observability/README.md): Grafana, the dashboards and alerts, retention, and what telemetry never records.
- [Security](docs/security/README.md): threat model, data inventory, key rotation, audit log, tool execution controls and a SOC 2 control mapping. To report a vulnerability, see [SECURITY.md](SECURITY.md).
- [Roadmap](ROADMAP.md): what's done, what's next, and why.
- [Instructions for the next stages](INSTRUCTIONS.md): how to build what comes next, the rules that must not break, and what "done" means.

## License

Copyright (C) 2026 SwarmForge Studio contributors.

SwarmForge Studio is free software under the
[GNU Affero General Public License, version 3](LICENSE) (AGPL-3.0-only).
You can run it, change it and offer it to your own customers; if you
change it and let people use it over a network, you must offer them your
changed source. A commercial license, for those who can't accept that
condition, is planned: see [LICENSING.md](LICENSING.md). Versions published before the
change stay available under the MIT license they came with.
