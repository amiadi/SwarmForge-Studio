"""The audit log: who did what security-relevant thing, when, to what,
and whether it was allowed.

What's recorded (see docs/security/audit-log.md for the full list):
creating swarms and starting runs, adding and removing org connections,
connecting and disconnecting personal services, changing an org's tool
policy, inbound webhooks that start runs or fail their signature check,
requests refused for lack of a role, reads of the audit log itself, and
platform-wide operations like key rotation. Credentials are never
written here: `details` goes through `redact_mapping` first, which drops
any value whose key looks secret and redacts secret-shaped strings.

Integrity: each org's events are numbered (`seq` = 1, 2, 3, ...) and
hash-chained — `hash = sha256(prev_hash + canonical JSON of the event)`.
A row changed, removed or reordered in the middle of the chain makes
`verify_chain` report the first bad `seq`. Removing events from the
*end* of the chain can't be detected from the chain alone; record the
head hash `verify_chain` returns somewhere outside this database (a
ticket, a log shipper, object storage with retention) to cover that.
On Postgres, migration 0005 also adds a trigger that refuses any UPDATE,
DELETE or TRUNCATE on the table, so changing it takes deliberately
dropping the trigger first.

Writes are best-effort by default: a failure to write an audit event is
logged at ERROR and doesn't fail the request that caused it (the action
itself has usually already happened by then). Monitor for those log
lines; see docs/security/audit-log.md.
"""

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from fastapi import Request
from sqlalchemy import Select, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.observability.metrics import AUDIT_EVENTS, AUDIT_WRITE_FAILURES
from app.security.models import GENESIS_HASH, AuditEvent
from app.security.redaction import redact_mapping

logger = logging.getLogger(__name__)

# org_id used for platform-wide events that belong to no org (key rotation).
PLATFORM_ORG = "__platform__"

ACTOR_USER = "user"
ACTOR_WEBHOOK = "webhook"
ACTOR_SYSTEM = "system"

OUTCOME_SUCCESS = "success"
OUTCOME_DENIED = "denied"
OUTCOME_FAILURE = "failure"

_WRITE_ATTEMPTS = 5


def _utc_iso(moment: datetime) -> str:
    if moment.tzinfo is None:  # SQLite hands timestamps back without a zone
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _hashed_fields(event: AuditEvent) -> dict[str, Any]:
    return {
        "org_id": event.org_id,
        "seq": event.seq,
        "created_at": _utc_iso(event.created_at),
        "actor_type": event.actor_type,
        "actor_id": event.actor_id,
        "action": event.action,
        "outcome": event.outcome,
        "resource_type": event.resource_type,
        "resource_id": event.resource_id,
        "ip_address": event.ip_address,
        "user_agent": event.user_agent,
        "details": event.details or {},
    }


def compute_hash(event: AuditEvent) -> str:
    canonical = json.dumps(
        _hashed_fields(event), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256((event.prev_hash + canonical).encode()).hexdigest()


def _session_factory() -> async_sessionmaker[AsyncSession]:
    from app.api.db import get_session_factory

    return get_session_factory()


async def _lock_org_chain(session: AsyncSession, org_id: str) -> None:
    """On Postgres, serialize writers to one org's chain for the length
    of the transaction. Elsewhere the unique (org_id, seq) constraint and
    the retry loop below do the job, just with more retries under load.
    """
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"audit:{org_id}"}
        )


def _one_line(value: object) -> str:
    """For the log: a value someone else may have chosen, on one line,
    so it can't make up log entries of its own."""
    return str(value).replace("\r", " ").replace("\n", " ")


async def record_event(
    *,
    org_id: str,
    action: str,
    outcome: str = OUTCOME_SUCCESS,
    actor_type: str = ACTOR_USER,
    actor_id: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
    details: dict[str, Any] | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    raise_on_error: bool = False,
) -> AuditEvent | None:
    """Appends one event to `org_id`'s chain in its own transaction, so
    it's kept even if the caller's own work is rolled back. Returns the
    stored event, or None if it couldn't be written (logged at ERROR)
    unless `raise_on_error` is set.
    """
    factory = session_factory or _session_factory()
    clean_details = redact_mapping(details or {})
    last_error: Exception | None = None
    for _ in range(_WRITE_ATTEMPTS):
        try:
            async with factory() as session:
                await _lock_org_chain(session, org_id)
                head = (
                    await session.execute(
                        select(AuditEvent.seq, AuditEvent.hash)
                        .where(AuditEvent.org_id == org_id)
                        .order_by(AuditEvent.seq.desc())
                        .limit(1)
                    )
                ).first()
                event = AuditEvent(
                    org_id=org_id,
                    seq=(head.seq + 1) if head else 1,
                    created_at=datetime.now(timezone.utc),
                    actor_type=actor_type,
                    actor_id=actor_id,
                    action=action,
                    outcome=outcome,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    ip_address=ip_address,
                    user_agent=(user_agent or None) and user_agent[:300],
                    details=clean_details,
                    prev_hash=head.hash if head else GENESIS_HASH,
                )
                event.hash = compute_hash(event)
                session.add(event)
                await session.commit()
                AUDIT_EVENTS.add(1, {"action": action, "outcome": outcome})
                return event
        except IntegrityError as exc:  # another writer took this seq; try the next one
            last_error = exc
            continue
        except Exception as exc:
            last_error = exc
            break
    AUDIT_WRITE_FAILURES.add(1, {"action": action})
    logger.error(
        "AUDIT WRITE FAILED: could not record %s (%s) for org %s: %s",
        _one_line(action),
        _one_line(outcome),
        _one_line(org_id),
        _one_line(last_error),
    )
    if raise_on_error and last_error is not None:
        raise last_error
    return None


def request_origin(request: Request | None) -> tuple[str | None, str | None]:
    """(client IP, user agent) for an audit event. The IP is the direct
    peer's; behind a reverse proxy, run uvicorn with `--proxy-headers`
    and `--forwarded-allow-ips` so this is the real client.
    """
    if request is None:
        return None, None
    ip = request.client.host if request.client else None
    return ip, request.headers.get("user-agent")


async def audit_user_action(
    request: Request | None,
    user: Any,
    action: str,
    *,
    outcome: str = OUTCOME_SUCCESS,
    resource_type: str | None = None,
    resource_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> AuditEvent | None:
    """Records an action taken by a signed-in user (an `AuthContext`)."""
    ip, user_agent = request_origin(request)
    merged = dict(details or {})
    if getattr(user, "roles", None) is not None:
        merged.setdefault("roles", sorted(user.roles))
    if getattr(user, "api_key_id", None):
        # The request came with a personal API key (its id), not a
        # sign-in. Named so redaction (app/security/redaction.py) keeps it.
        merged.setdefault("via_key", user.api_key_id)
    return await record_event(
        org_id=user.org_id,
        action=action,
        outcome=outcome,
        actor_type=ACTOR_USER,
        actor_id=user.user_id,
        resource_type=resource_type,
        resource_id=resource_id,
        ip_address=ip,
        user_agent=user_agent,
        details=merged,
    )


# --- Reading --------------------------------------------------------------


@dataclass
class AuditFilters:
    action: str | None = None  # exact, or a prefix ending in "*" ("run.*")
    actor_id: str | None = None
    outcome: str | None = None
    resource_type: str | None = None
    resource_id: str | None = None
    since: datetime | None = None
    until: datetime | None = None


def _filtered(query: Select, org_id: str | None, filters: AuditFilters) -> Select:
    if org_id is not None:
        query = query.where(AuditEvent.org_id == org_id)
    if filters.action:
        if filters.action.endswith("*"):
            query = query.where(AuditEvent.action.startswith(filters.action[:-1]))
        else:
            query = query.where(AuditEvent.action == filters.action)
    if filters.actor_id:
        query = query.where(AuditEvent.actor_id == filters.actor_id)
    if filters.outcome:
        query = query.where(AuditEvent.outcome == filters.outcome)
    if filters.resource_type:
        query = query.where(AuditEvent.resource_type == filters.resource_type)
    if filters.resource_id:
        query = query.where(AuditEvent.resource_id == filters.resource_id)
    if filters.since:
        query = query.where(AuditEvent.created_at >= filters.since)
    if filters.until:
        query = query.where(AuditEvent.created_at < filters.until)
    return query


async def list_events(
    session: AsyncSession,
    org_id: str | None,
    filters: AuditFilters,
    limit: int,
    offset: int,
) -> tuple[list[AuditEvent], int]:
    """Newest first. `org_id=None` means every org (actor-scoped reads)."""
    rows = await session.scalars(
        _filtered(select(AuditEvent), org_id, filters)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.seq.desc())
        .limit(limit)
        .offset(offset)
    )
    total = await session.scalar(
        _filtered(select(func.count()).select_from(AuditEvent), org_id, filters)
    )
    return list(rows.all()), int(total or 0)


@dataclass
class ChainVerification:
    ok: bool
    events_checked: int
    head_seq: int
    head_hash: str
    first_invalid_seq: int | None = None
    reason: str | None = None


async def verify_chain(
    session: AsyncSession, org_id: str, batch_size: int = 1000
) -> ChainVerification:
    """Walks `org_id`'s chain from the start, checking numbering, links
    and each event's own hash. Stops at the first problem.
    """
    expected_seq = 1
    prev_hash = GENESIS_HASH
    checked = 0
    while True:
        batch = list(
            (
                await session.scalars(
                    select(AuditEvent)
                    .where(AuditEvent.org_id == org_id, AuditEvent.seq >= expected_seq)
                    .order_by(AuditEvent.seq)
                    .limit(batch_size)
                )
            ).all()
        )
        if not batch:
            break
        for event in batch:
            problem = None
            if event.seq != expected_seq:
                problem = f"expected seq {expected_seq}, found {event.seq} (events missing)"
            elif event.prev_hash != prev_hash:
                problem = "prev_hash doesn't match the previous event's hash"
            elif compute_hash(event) != event.hash:
                problem = "event contents don't match its hash (modified)"
            if problem:
                return ChainVerification(
                    ok=False,
                    events_checked=checked,
                    head_seq=expected_seq - 1,
                    head_hash=prev_hash,
                    first_invalid_seq=expected_seq,
                    reason=problem,
                )
            checked += 1
            expected_seq += 1
            prev_hash = event.hash
    return ChainVerification(
        ok=True, events_checked=checked, head_seq=expected_seq - 1, head_hash=prev_hash
    )
