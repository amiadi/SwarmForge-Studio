"""`submit_swarm_run` is re-exported lazily (via `__getattr__`, PEP 562)
rather than imported here at module level. `app.durable.client` imports
`app.durable.worker`, which imports `app.durable.activities` and
`app.durable.workflows` directly (no `workflow.unsafe.imports_passed_through`
guard — that guard only applies inside workflows.py's own import of
activities.py). If this package's `__init__` imported `client` eagerly,
Temporal's workflow sandbox would run that whole chain — pulling
litellm/langgraph/requests/urllib3 into the sandbox — every time it
re-imports this package to validate/prepare `SwarmWorkflow`, which crashes
with a `RestrictedWorkflowAccessError`. Deferring the import to attribute
access means it only happens when something actually calls
`submit_swarm_run`, never during workflow sandbox preparation.
"""

from app.durable.workflows import (
    StepResult,
    SwarmAgentConfig,
    SwarmWorkflow,
    SwarmWorkflowInput,
    SwarmWorkflowResult,
)

__all__ = [
    "StepResult",
    "SwarmAgentConfig",
    "SwarmWorkflow",
    "SwarmWorkflowInput",
    "SwarmWorkflowResult",
    "submit_swarm_run",
]


def __getattr__(name: str) -> object:
    if name == "submit_swarm_run":
        from app.durable.client import submit_swarm_run

        return submit_swarm_run
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
