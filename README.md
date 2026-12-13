# SwarmForge-Studio

This is a demonstration project for the SwarmForge Studio environment. It contains a simple Python "Hello World" application designed to validate project structure initialization and GitHub integration.

## Project Structure

- `app/`: Contains the main application logic.
- `tests/`: Contains unit tests for the application.
- `requirements.txt`: Lists Python dependencies.
- `.gitignore`: Specifies files to be ignored by Git.

## Development

Install dev dependencies:
```bash
pip install -e ".[dev]"
```

Run the application:
```bash
python app/main.py
```

Run lint, type check, and tests:
```bash
ruff check .
mypy app
pytest
```

CI runs all of the above on every pull request (see `.github/workflows/ci.yml`).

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
tool-calling loop (`app/agents/turn.py`) — only over BYOK today, since the
OpenAI BYOS provider doesn't parse tool calls yet.

`app/durable` is the same pipeline shape, including dynamic routing: each
agent's turn (model calls and any tool calls, via the same `run_agent_turn`
loop) runs as a retried Temporal activity, and the run survives a worker
crash/restart — self-hosted Temporal only (no Temporal Cloud). Agents are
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
- `GET /v1/swarms`, `GET /v1/swarms/{id}` — list / fetch a definition
- `POST /v1/swarms/{id}/runs` — start a run; body is `{"task": "...",
  "credential": {"kind": "api_key" | "subscription" | "local", ...}}`
  (same three kinds `RunAgentStepInput.to_credential` understands)
- `GET /v1/swarms/{id}/runs` — list a swarm's runs
- `GET /v1/runs/{id}` — fetch one run; if it's still `pending`/`running`,
  this is also what syncs its status/result from Temporal (write-through
  on read, not a background poller — the natural next step if callers
  need push updates instead of polling this)

Auth/multi-tenancy is Phase 3; this layer has none yet.

For local development:
```bash
docker compose -f docker-compose.api.yml up -d   # Postgres for swarm/run metadata, on :5433
alembic upgrade head                             # create swarm_definitions/runs tables
docker compose -f docker-compose.temporal.yml up -d && python -m app.durable.worker  # Phase 1c, see above
uvicorn app.api.main:app --reload
```

## Mission Objective
The goal of this project is to automate the creation of a standard Python project structure, verify GitHub connectivity, and ensure baseline code quality through automated checks — and to grow into a platform for building and coordinating multi-agent swarms. See [ROADMAP.md](ROADMAP.md) for the phased plan.
