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
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from temporalio.api.common.v1 import WorkflowExecution as ExecutionRef
from temporalio.api.enums.v1 import (
    EventType,
    NamespaceState,
    PendingActivityState,
    TaskQueueType,
)
from temporalio.api.namespace.v1 import NamespaceConfig
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflowservice.v1 import (
    DescribeNamespaceRequest,
    DescribeTaskQueueRequest,
    GetSystemInfoRequest,
    PauseActivityRequest,
    ResetActivityRequest,
    ResetWorkflowExecutionRequest,
    UnpauseActivityRequest,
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
ACTIVITY_ACTIONS = ("pause", "unpause", "reset")
IDENTITY = "swarmforge-system-admin"
# How much history a reset-point list reads, and how many points it
# returns: enough for any run a person would pick a step from.
MAX_HISTORY_EVENTS = 5000
MAX_RESET_POINTS = 200
MAX_QUERY_LENGTH = 500
_TYPE_NAME = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")
_ID_PREFIX = re.compile(r"^[A-Za-z0-9_.:@/-]{1,200}$")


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


def _ts(message: Any, field: str) -> str | None:
    return (
        _iso(getattr(message, field).ToDatetime(tzinfo=timezone.utc))
        if message.HasField(field)
        else None
    )


def build_query(
    status: str | None,
    workflow_type: str | None = None,
    id_prefix: str | None = None,
    query: str | None = None,
) -> str | None:
    """One visibility query from the list page's filters. The free-form
    `query` is Temporal's own list-filter language, for system admins
    only; the other parts are checked so they can't change its meaning."""
    parts: list[str] = []
    if status:
        if status not in _STATUS_QUERY:
            raise ValueError(f"status must be one of {', '.join(_STATUS_QUERY)}")
        parts.append(f"ExecutionStatus='{_STATUS_QUERY[status]}'")
    if workflow_type:
        if not _TYPE_NAME.match(workflow_type):
            raise ValueError("workflow type may hold letters, digits and _ . : - only")
        parts.append(f"WorkflowType='{workflow_type}'")
    if id_prefix:
        if not _ID_PREFIX.match(id_prefix):
            raise ValueError("a workflow id search may hold letters, digits and _ . : @ / - only")
        parts.append(f"WorkflowId STARTS_WITH '{id_prefix}'")
    if query:
        query = query.strip()
        if len(query) > MAX_QUERY_LENGTH:
            raise ValueError(f"the query is longer than {MAX_QUERY_LENGTH} characters")
        if query:
            parts.append(f"({query})" if parts else query)
    return " AND ".join(parts) or None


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
            day = _since(timedelta(days=1))
            closed: dict[str, int] = {}
            for name, value in (
                ("failed", "Failed"),
                ("completed", "Completed"),
                ("canceled", "Canceled"),
                ("terminated", "Terminated"),
                ("timed_out", "TimedOut"),
            ):
                counted = await self.client.count_workflows(
                    f"ExecutionStatus='{value}' AND CloseTime > '{day}'"
                )
                closed[name] = counted.count
        except RPCError as exc:
            raise _rpc(exc) from exc
        try:
            version = await self.server_version()
        except Exception:  # noqa: BLE001 - the version is a nice-to-have
            version = None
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
            "failed_last_day": closed["failed"],
            "closed_last_day": closed,
            "server_version": version,
            "namespace_description": namespace.namespace_info.description or None,
            "namespace_owner": namespace.namespace_info.owner_email or None,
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
        self,
        status: str | None,
        limit: int,
        page_token: str | None,
        *,
        workflow_type: str | None = None,
        id_prefix: str | None = None,
        query: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        query = build_query(status, workflow_type, id_prefix, query)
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
                "activity_id": a.activity_id,
                "type": a.activity_type.name,
                "paused": bool(getattr(a, "paused", False)),
                "maximum_attempts": a.maximum_attempts,
                "scheduled_at": _ts(a, "scheduled_time"),
                "last_started_at": _ts(a, "last_started_time"),
                "last_heartbeat_at": _ts(a, "last_heartbeat_time"),
                "next_attempt_at": _ts(a, "next_attempt_schedule_time"),
                "last_worker": a.last_worker_identity or None,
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

    async def reset_points(self, workflow_id: str) -> list[dict[str, Any]]:
        """The places a run can be reset to: each completed workflow
        task, with the steps (activities) the run started right after it,
        so a person picks "start again before step N" rather than an
        event number. The newest point comes first."""
        points: list[dict[str, Any]] = []
        seen = 0
        try:
            async for event in self.client.get_workflow_handle(workflow_id).fetch_history_events():
                seen += 1
                if seen > MAX_HISTORY_EVENTS:
                    break
                kind = event.event_type
                if kind == EventType.EVENT_TYPE_WORKFLOW_TASK_COMPLETED:
                    points.append(
                        {
                            "event_id": event.event_id,
                            "time": _iso(event.event_time.ToDatetime(tzinfo=timezone.utc)),
                            "steps": [],
                        }
                    )
                elif kind == EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED and points:
                    steps = points[-1]["steps"]
                    if len(steps) < 10:
                        steps.append(
                            event.activity_task_scheduled_event_attributes.activity_type.name
                        )
        except RPCError as exc:
            if exc.status == RPCStatusCode.NOT_FOUND:
                raise AdminNotFound(f"no workflow with id {workflow_id!r}") from exc
            raise _rpc(exc) from exc
        for number, point in enumerate(points, start=1):
            point["number"] = number
        return list(reversed(points))[:MAX_RESET_POINTS]

    async def reset(self, workflow_id: str, event_id: int, reason: str) -> str:
        """Starts the workflow again from a reset point. Temporal ends the
        current run and starts a new run with the same workflow id, which
        replays everything up to that point and carries on from there.
        Returns the new run's id."""
        points = {p["event_id"] for p in await self.reset_points(workflow_id)}
        if event_id not in points:
            raise ValueError("that isn't one of this workflow's reset points")
        try:
            response = await self.client.workflow_service.reset_workflow_execution(
                ResetWorkflowExecutionRequest(
                    namespace=self.namespace,
                    workflow_execution=ExecutionRef(workflow_id=workflow_id),
                    reason=reason,
                    workflow_task_finish_event_id=event_id,
                    request_id=str(uuid.uuid4()),
                    identity=IDENTITY,
                )
            )
        except RPCError as exc:
            raise _rpc(exc) from exc
        return str(response.run_id)

    async def activity(self, workflow_id: str, activity_id: str, action: str) -> None:
        """Pauses a step that keeps failing, lets it go on, or resets it
        (attempts back to 1, run again now). Temporal's activity
        operations, a public preview from server 1.28."""
        if action not in ACTIVITY_ACTIONS:
            raise ValueError(f"action must be one of {', '.join(ACTIVITY_ACTIONS)}")
        execution = ExecutionRef(workflow_id=workflow_id)
        service = self.client.workflow_service
        ns, who = self.namespace, IDENTITY
        try:
            if action == "pause":
                await service.pause_activity(
                    PauseActivityRequest(
                        namespace=ns,
                        execution=execution,
                        identity=who,
                        id=activity_id,
                        reason="paused by a system admin",
                    )
                )
            elif action == "unpause":
                await service.unpause_activity(
                    UnpauseActivityRequest(
                        namespace=ns,
                        execution=execution,
                        identity=who,
                        id=activity_id,
                        reset_attempts=True,
                    )
                )
            else:
                await service.reset_activity(
                    ResetActivityRequest(
                        namespace=ns,
                        execution=execution,
                        identity=who,
                        id=activity_id,
                        reset_heartbeat=True,
                    )
                )
        except RPCError as exc:
            if exc.status == RPCStatusCode.NOT_FOUND:
                raise AdminNotFound(
                    f"no pending step {activity_id!r} in workflow {workflow_id!r}"
                ) from exc
            if exc.status in (RPCStatusCode.UNIMPLEMENTED, RPCStatusCode.PERMISSION_DENIED):
                raise UpstreamError(
                    SERVICE,
                    501,
                    "this Temporal server doesn't allow step operations "
                    f"(they need server 1.28 or later): {exc.message[:200]}",
                ) from exc
            raise _rpc(exc) from exc

    async def schedules(self, limit: int = 200) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        try:
            async for entry in await self.client.list_schedules(page_size=100):
                state = entry.schedule.state if entry.schedule else None
                action = entry.schedule.action if entry.schedule else None
                info = entry.info
                recent = info.recent_actions[-1] if info and info.recent_actions else None
                result.append(
                    {
                        "schedule_id": entry.id,
                        "workflow_type": getattr(action, "workflow", None),
                        "paused": bool(state and state.paused),
                        "note": (state.note or None) if state else None,
                        "next_runs": [_iso(t) for t in (info.next_action_times if info else [])][
                            :3
                        ],
                        "last_run_at": _iso(recent.started_at) if recent else None,
                    }
                )
                if len(result) >= limit:
                    break
        except RPCError as exc:
            raise _rpc(exc) from exc
        return result

    async def trigger_schedule(self, schedule_id: str) -> None:
        try:
            await self.client.get_schedule_handle(schedule_id).trigger()
        except RPCError as exc:
            if exc.status == RPCStatusCode.NOT_FOUND:
                raise AdminNotFound(f"no schedule with id {schedule_id!r}") from exc
            raise _rpc(exc) from exc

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
