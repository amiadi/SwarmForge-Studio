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
`SwarmAgentConfig.router_name` a run might use. A pip-installed
third-party tool package registers itself automatically instead, via a
`swarmforge.tools` entry point — see app/tools/plugins.py.
"""

import asyncio
import logging
import os

from temporalio.client import Client
from temporalio.worker import Worker
from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner, SandboxRestrictions

from app.durable.activities import resolve_route, run_agent_step
from app.durable.codec import data_converter
from app.durable.scheduled_activity import start_scheduled_run
from app.durable.scheduled_workflow import ScheduledRunWorkflow
from app.durable.workflows import SwarmWorkflow
from app.observability import (
    configure_logging,
    setup_telemetry,
    temporal_interceptors,
    temporal_runtime,
)
from app.tools import load_tool_plugins

logger = logging.getLogger(__name__)

TASK_QUEUE = "swarmforge-swarm"


def workflow_runner() -> SandboxedWorkflowRunner:
    """Temporal's workflow sandbox, with OpenTelemetry passed through.

    The tracing interceptor (app/observability/telemetry.py) and the log
    formatter touch OpenTelemetry while a workflow runs. Inside the
    sandbox a module that isn't passed through is imported afresh, and
    OpenTelemetry reads environment variables when it's imported, which
    the sandbox refuses, so the activation would fail. Passing it through
    uses the worker's own copy instead; this is what Temporal's
    OpenTelemetry plugin does too.
    """
    return SandboxedWorkflowRunner(
        restrictions=SandboxRestrictions.default.with_passthrough_modules("opentelemetry")
    )


SERVICE_NAME = "swarmforge-worker"


async def main() -> None:
    # Phase 6: JSON logs, and traces/metrics when configured; the log
    # redaction from Phase 5 comes with configure_logging.
    configure_logging(SERVICE_NAME)
    setup_telemetry(SERVICE_NAME)
    plugin_tools = load_tool_plugins()
    if plugin_tools:
        logger.info("loaded tool plugins: %s", ", ".join(plugin_tools))
    # So the web interface can offer these tools by name (app/tools/
    # catalog.py); the API process never loads them itself.
    from app.tools.catalog import publish as publish_tool_catalog

    await publish_tool_catalog()
    from app.security.sandbox_check import report

    lines, sandbox_ok = report()
    logger.log(
        logging.INFO if sandbox_ok else logging.ERROR,
        "tool sandbox: %s",
        "; ".join(line.strip() for line in lines),
    )

    address = os.environ.get("TEMPORAL_ADDRESS", "localhost:7233")
    # The tracing interceptor continues each run's trace (started by the
    # API) into the workflow and its activities; the runtime serves the
    # Temporal SDK's own metrics for Prometheus when configured.
    # Same payload encryption as the API's client (app/durable/codec.py).
    client = await Client.connect(
        address,
        interceptors=temporal_interceptors(),
        runtime=temporal_runtime(),
        data_converter=data_converter(),
    )
    worker = Worker(
        client,
        task_queue=TASK_QUEUE,
        # ScheduledRunWorkflow: a schedule firing (app/api/schedules.py).
        workflows=[SwarmWorkflow, ScheduledRunWorkflow],
        activities=[run_agent_step, resolve_route, start_scheduled_run],
        workflow_runner=workflow_runner(),
    )
    await worker.run()


if __name__ == "__main__":
    asyncio.run(main())
