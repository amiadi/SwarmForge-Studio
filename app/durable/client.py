"""Client helper for submitting and awaiting a `SwarmWorkflow` run.

Until now, Phase 1c only shipped the worker side (`app/durable/worker.py`)
— nothing actually started a workflow run. `submit_swarm_run` is the other
half: it connects to the self-hosted Temporal server, starts a
`SwarmWorkflow` on the shared task queue, and awaits its result, giving
callers a single async function with the same shape as calling the
LangGraph pipeline directly.
"""

import os
import uuid

from temporalio.client import Client

from app.durable.codec import data_converter
from app.durable.worker import TASK_QUEUE
from app.durable.workflows import SwarmWorkflow, SwarmWorkflowInput, SwarmWorkflowResult
from app.observability import temporal_interceptors


async def submit_swarm_run(
    workflow_input: SwarmWorkflowInput,
    address: str | None = None,
    workflow_id: str | None = None,
) -> SwarmWorkflowResult:
    """Starts a `SwarmWorkflow` run on a self-hosted Temporal server and awaits it.

    `address` defaults to the `TEMPORAL_ADDRESS` env var (then
    "localhost:7233"), matching `app.durable.worker.main`. `workflow_id`
    defaults to a fresh UUID-suffixed id; pass a stable one if the caller
    wants to dedupe or look the run up later via the Temporal UI/CLI.
    """
    client = await Client.connect(
        address or os.environ.get("TEMPORAL_ADDRESS", "localhost:7233"),
        interceptors=temporal_interceptors(),
        data_converter=data_converter(),
    )
    handle = await client.start_workflow(
        SwarmWorkflow.run,
        workflow_input,
        id=workflow_id or f"swarmforge-swarm-{uuid.uuid4()}",
        task_queue=TASK_QUEUE,
    )
    result: SwarmWorkflowResult = await handle.result()
    return result
