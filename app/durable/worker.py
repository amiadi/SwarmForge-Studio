"""Entry point for a Temporal worker, against a self-hosted Temporal server.

Start a local server for development with:
    docker compose -f docker-compose.temporal.yml up

Then run this module (e.g. `python -m app.durable.worker`). Set
TEMPORAL_ADDRESS to point at a different self-hosted server; there is no
Temporal Cloud support here by design (see ROADMAP.md, Phase 1c).

If any swarm run uses tools, call `app.tools.register_tool(...)` for each
one before `main()` runs — a `SwarmAgentConfig.tool_names` entry the
registry doesn't have raises when the activity tries to resolve it. Same
for dynamic routing: call `app.agents.register_router(...)` for each
`SwarmAgentConfig.router_name` a run might use.
"""

import asyncio
import os

from temporalio.client import Client
from temporalio.worker import Worker

from app.durable.activities import resolve_route, run_agent_step
from app.durable.workflows import SwarmWorkflow

TASK_QUEUE = "swarmforge-swarm"


async def main() -> None:
    address = os.environ.get("TEMPORAL_ADDRESS", "localhost:7233")
    client = await Client.connect(address)
    worker = Worker(
        client,
        task_queue=TASK_QUEUE,
        workflows=[SwarmWorkflow],
        activities=[run_agent_step, resolve_route],
    )
    await worker.run()


if __name__ == "__main__":
    asyncio.run(main())
