"""Workflows for tests/test_workflow_sandbox_logging.py.

Kept in a module of their own because Temporal's sandbox imports a
workflow's module afresh, and a test module (with its fixtures and
imports) isn't safe to import there.
"""

from temporalio import workflow


@workflow.defn
class LogsInsideWorkflow:
    @workflow.run
    async def run(self) -> str:
        workflow.logger.warning("logged from inside the workflow")
        return "ok"


@workflow.defn
class FailsItsActivation:
    @workflow.run
    async def run(self) -> str:
        # Not a Temporal failure type, so the SDK fails the workflow task
        # and logs "Failed activation ..." with this exception attached.
        raise RuntimeError("the real cause of the failed activation")
