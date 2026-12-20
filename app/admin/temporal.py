"""Temporal, for the system admin API: the namespace runs live in
(state, how long finished workflows are kept), whether workers are
polling, and the workflows themselves, with the org each belongs to.

It uses the API's own connection to Temporal
(`SWARMFORGE_TEMPORAL_ADDRESS`), with the same payload codec as runs
(app/durable/codec.py), so nothing new needs setting up. Payloads stay
encrypted: this lists and stops workflows, it never shows what a run
read or wrote.
"""

from __future__ import annotations

import base64
import binascii
from datetime import datetime, timedelta, timezone
from typing import Any

from temporalio.api.enums.v1 import NamespaceState, PendingActivityState, TaskQueueType
from temporalio.api.namespace.v1 import NamespaceConfig
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflowservice.v1 import (
    DescribeNamespaceRequest,
    DescribeTaskQueueRequest,
    GetSystemInfoRequest,
    UpdateNamespaceRequest,
)
from temporalio.client import Client, WorkflowExecution, WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode

from app.admin.common import AdminNotFound, UpstreamError
from app.api.config import Settings

SERVICE = "Temporal"
STATUSES = {
    "running": WorkflowExecutionStatus.RUNNING,
    "completed": WorkflowExecutionStatus.COMPLETED,
    "failed": WorkflowExecutionStatus.FAILED,
    "canceled": WorkflowExecutionStatus.CANCELED,
    "terminated": WorkflowExecutionStatus.TERMINATED,
    "continued_as_new": WorkflowExecutionStatus.CONTINUED_AS_NEW,
    "timed_out": WorkflowExecutionStatus.TIMED_OUT,
}
_STATUS_QUERY = {
    "running": "Running",
    "completed": "Completed",
    "failed": "Failed",
    "canceled": "Canceled",
    "terminated": "Terminated",
    "continued_as_new": "ContinuedAsNew",
    "timed_out": "TimedOut",
}
MIN_RETENTION_DAYS = 1
MAX_RETENTION_DAYS = 365


def status_name(status: WorkflowExecutionStatus | None) -> str:
    for name, value in STATUSES.items():
        if value == status:
            return name
    return "unknown"


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _workflow(execution: WorkflowExecution) -> dict[str, Any]:
    return {
        "workflow_id": execution.id,
        "run_id": execution.run_id,
        "type": execution.workflow_type,
        "status": status_name(execution.status),
        "task_queue": execution.task_queue,
        "started_at": _iso(execution.start_time),
        "closed_at": _iso(execution.close_time),
        "history_length": execution.history_length,
    }


def _rpc(exc: RPCError) -> UpstreamError:
    status = {RPCStatusCode.NOT_FOUND: 404, RPCStatusCode.INVALID_ARGUMENT: 400}.get(
        exc.status, 502
    )
    return UpstreamError(SERVICE, status, exc.message[:300] or exc.status.name)


class TemporalAdmin:
    def __init__(self, settings: Settings, client: Client):
        self.settings = settings
        self.client = client
        self.namespace = settings.temporal_namespace

    @classmethod
    async def connect(cls, settings: Settings) -> TemporalAdmin:
        # Imported here: the codec pulls in the key ring.
        from app.durable.codec import data_converter

        try:
            client = await Client.connect(
                settings.temporal_address,
                namespace=settings.temporal_namespace,
                data_converter=data_converter(),
            )
        except Exception as exc:  # connection refused, DNS, TLS
            raise UpstreamError(SERVICE, 0, f"can't be reached: {type(exc).__name__}") from exc
        return cls(settings, client)

    async def overview(self, task_queue: str) -> dict[str, Any]:
        service = self.client.workflow_service
        try:
            healthy = await self.client.service_client.check_health()
            namespace = await service.describe_namespace(
                DescribeNamespaceRequest(namespace=self.namespace)
            )
            pollers: dict[str, list[dict[str, Any]]] = {}
            for name, kind in (
                ("workflow", TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW),
                ("activity", TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY),
            ):
                described = await service.describe_task_queue(
                    DescribeTaskQueueRequest(
                        namespace=self.namespace,
                        task_queue=TaskQueue(name=task_queue),
                        task_queue_type=kind,
                    )
                )
                pollers[name] = [
                    {
                        "identity": p.identity,
                        "last_seen": _iso(p.last_access_time.ToDatetime())
                        if p.HasField("last_access_time")
                        else None,
                    }
                    for p in described.pollers
                ]
            running = await self.client.count_workflows("ExecutionStatus='Running'")
            failed = await self.client.count_workflows(
                "ExecutionStatus='Failed' AND CloseTime > '" + _since(timedelta(days=1)) + "'"
            )
        except RPCError as exc:
            raise _rpc(exc) from exc
        retention = namespace.config.workflow_execution_retention_ttl
        return {
            "healthy": bool(healthy),
            "namespace": self.namespace,
            "namespace_state": NamespaceState.Name(namespace.namespace_info.state)
            .removeprefix("NAMESPACE_STATE_")
            .lower(),
            "retention_days": round(retention.ToTimedelta().total_seconds() / 86400, 2)
            if namespace.config.HasField("workflow_execution_retention_ttl")
            else None,
            "task_queue": task_queue,
            "workers": pollers,
            "running_workflows": running.count,
            "failed_last_day": failed.count,
        }

    async def server_version(self) -> str | None:
        """The Temporal server's own version, as it reports it."""
        try:
            info = await self.client.workflow_service.get_system_info(GetSystemInfoRequest())
        except RPCError as exc:
            raise _rpc(exc) from exc
        return info.server_version or None

    async def set_retention(self, days: int) -> None:
        if not MIN_RETENTION_DAYS <= days <= MAX_RETENTION_DAYS:
            raise ValueError(f"retention must be {MIN_RETENTION_DAYS} to {MAX_RETENTION_DAYS} days")
        config = NamespaceConfig()
        config.workflow_execution_retention_ttl.FromTimedelta(timedelta(days=days))
        try:
            await self.client.workflow_service.update_namespace(
                UpdateNamespaceRequest(namespace=self.namespace, config=config)
            )
        except RPCError as exc:
            raise _rpc(exc) from exc

    async def list_workflows(
        self, status: str | None, limit: int, page_token: str | None
    ) -> tuple[list[dict[str, Any]], str | None]:
        query = None
        if status:
            if status not in _STATUS_QUERY:
                raise ValueError(f"status must be one of {', '.join(_STATUS_QUERY)}")
            query = f"ExecutionStatus='{_STATUS_QUERY[status]}'"
        token = None
        if page_token:
            try:
                token = base64.urlsafe_b64decode(page_token.encode())
            except (binascii.Error, ValueError) as exc:
                raise ValueError("page_token is not one this API gave out") from exc
        try:
            iterator = self.client.list_workflows(query, page_size=limit, next_page_token=token)
            await iterator.fetch_next_page()
        except RPCError as exc:
            raise _rpc(exc) from exc
        page = [_workflow(w) for w in iterator.current_page or []][:limit]
        next_token = iterator.next_page_token
        return page, (base64.urlsafe_b64encode(next_token).decode() if next_token else None)

    async def describe(self, workflow_id: str) -> dict[str, Any]:
        try:
            description = await self.client.get_workflow_handle(workflow_id).describe()
        except RPCError as exc:
            if exc.status == RPCStatusCode.NOT_FOUND:
                raise AdminNotFound(f"no workflow with id {workflow_id!r}") from exc
            raise _rpc(exc) from exc
        result = _workflow(description)
        raw = description.raw_description
        result["pending_activities"] = [
            {
                "type": a.activity_type.name,
                "state": PendingActivityState.Name(a.state)
                .removeprefix("PENDING_ACTIVITY_STATE_")
                .lower(),
                "attempt": a.attempt,
                "last_failure": (a.last_failure.message[:300] or None)
                if a.HasField("last_failure")
                else None,
            }
            for a in raw.pending_activities
        ]
        return result

    async def cancel(self, workflow_id: str) -> None:
        await self._stop(workflow_id, terminate=False, reason=None)

    async def terminate(self, workflow_id: str, reason: str) -> None:
        await self._stop(workflow_id, terminate=True, reason=reason)

    async def _stop(self, workflow_id: str, *, terminate: bool, reason: str | None) -> None:
        handle = self.client.get_workflow_handle(workflow_id)
        try:
            description = await handle.describe()
            if description.status != WorkflowExecutionStatus.RUNNING:
                raise ValueError(
                    f"the workflow isn't running (it's {status_name(description.status)})"
                )
            if terminate:
                await handle.terminate(reason=reason)
            else:
                await handle.cancel()
        except RPCError as exc:
            if exc.status == RPCStatusCode.NOT_FOUND:
                raise AdminNotFound(f"no workflow with id {workflow_id!r}") from exc
            raise _rpc(exc) from exc


def _since(delta: timedelta) -> str:
    return (datetime.now(timezone.utc) - delta).strftime("%Y-%m-%dT%H:%M:%SZ")
