"""What needs the person: the list at the top of the home page.

Instead of a wall of counters, the home page starts with the few things
someone has to act on in the space they're in (personal or an org):

- `run_failed`: a run that failed in the last week, of a swarm they can
  see, that they started or whose swarm they can edit.
- `schedule_paused`: a schedule SwarmForge paused because its owner may
  no longer run the swarm (app/durable/scheduled_activity.py), and
  `schedule_failing`: one whose last firing started no run (no saved
  key, the tool policy refused it, ...). For people who can edit the
  swarm, and for whoever made the schedule.
- `api_key_expiring`: one of their own personal API keys that expires
  within two weeks, or expired in the last week.
- `swarm_no_sponsor`: a swarm with its own access settings (not an old
  "by role" one) whose sponsor left the org. For org admins and the
  swarm's owners.

Each item has a key. Clearing an item (`dismiss`) hides it for that
person in that space; a later failure of the same schedule, for example,
has a new key and shows again. Approvals that wait on a person come with
the approval step before a tool runs (improvement plan PR 16).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import access
from app.api.auth import AuthContext, is_personal
from app.api.models import (
    ApiKey,
    AttentionDismissal,
    Run,
    RunStatus,
    Schedule,
    SwarmDefinition,
)

FAILED_RUN_DAYS = 7
KEY_WARNING_DAYS = 14
EXPIRED_KEY_DAYS = 7
MAX_FAILED_RUNS = 50
# Cleared items are forgotten after this; whatever they pointed at is
# older than every window above by then.
DISMISSAL_DAYS = 30

HIGH = "high"
MEDIUM = "medium"
LOW = "low"
_ORDER = {HIGH: 0, MEDIUM: 1, LOW: 2}


@dataclass(frozen=True)
class Item:
    key: str
    kind: str
    severity: str
    at: datetime
    # What it's about, for the page to word and link.
    target_id: str
    name: str | None = None
    swarm_id: str | None = None
    swarm_name: str | None = None
    detail: str | None = None
    extra: dict[str, str] = field(default_factory=dict)


def _stamp(value: datetime | None) -> str:
    return value.strftime("%Y%m%dT%H%M%S") if value else "never"


def _aware(value: datetime) -> datetime:
    # SQLite gives back naive datetimes; Postgres aware ones.
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _first_line(text: str | None, limit: int = 200) -> str | None:
    if not text:
        return None
    line = text.strip().splitlines()[0] if text.strip() else ""
    return (line[: limit - 1] + "…") if len(line) > limit else (line or None)


def _legacy(swarm: SwarmDefinition) -> bool:
    """Swarms from before teams: everyone in the org, by role."""
    return swarm.visibility == "org" and swarm.org_level == "by_role"


async def dismissed_keys(session: AsyncSession, user: AuthContext) -> set[str]:
    rows = await session.scalars(
        select(AttentionDismissal.item_key).where(
            AttentionDismissal.org_id == user.org_id,
            AttentionDismissal.user_id == user.user_id,
        )
    )
    return set(rows.all())


async def items(
    session: AsyncSession, user: AuthContext, now: datetime | None = None
) -> list[Item]:
    """What needs `user` in their current space, most pressing first,
    without the ones they cleared."""
    now = now or datetime.now(timezone.utc)
    who = await access.caller(session, user)
    levels = await access.levels(session, user.org_id, who)
    swarms = (
        {
            s.id: s
            for s in (
                await session.scalars(
                    select(SwarmDefinition).where(SwarmDefinition.id.in_(list(levels)))
                )
            ).all()
        }
        if levels
        else {}
    )

    def level(swarm_id: str) -> str | None:
        found = levels.get(swarm_id)
        return found.level if found else None

    found: list[Item] = []

    if swarms:
        runs = (
            await session.scalars(
                select(Run)
                .where(
                    Run.org_id == user.org_id,
                    Run.status == RunStatus.failed,
                    Run.updated_at >= now - timedelta(days=FAILED_RUN_DAYS),
                    Run.swarm_id.in_(list(swarms)),
                )
                .order_by(Run.updated_at.desc())
                .limit(MAX_FAILED_RUNS)
            )
        ).all()
        for run in runs:
            if run.started_by != user.user_id and not access.at_least(level(run.swarm_id), "edit"):
                continue
            found.append(
                Item(
                    key=f"run_failed:{run.id}",
                    kind="run_failed",
                    severity=HIGH,
                    at=_aware(run.updated_at),
                    target_id=run.id,
                    swarm_id=run.swarm_id,
                    swarm_name=swarms[run.swarm_id].name,
                    detail=_first_line(run.error),
                )
            )

        schedules = (
            await session.scalars(
                select(Schedule).where(
                    Schedule.org_id == user.org_id, Schedule.swarm_id.in_(list(swarms))
                )
            )
        ).all()
        for schedule in schedules:
            mine = schedule.created_by == user.user_id
            if not mine and not access.at_least(level(schedule.swarm_id), "edit"):
                continue
            reason = schedule.last_error or ""
            if not schedule.enabled and reason.startswith("paused:"):
                kind, severity, detail = "schedule_paused", HIGH, reason.removeprefix("paused:")
            elif schedule.enabled and reason:
                kind, severity, detail = "schedule_failing", MEDIUM, reason
            else:
                continue
            found.append(
                Item(
                    key=f"{kind}:{schedule.id}:{_stamp(schedule.last_fired_at)}",
                    kind=kind,
                    severity=severity,
                    at=_aware(schedule.last_fired_at or schedule.updated_at),
                    target_id=schedule.id,
                    name=schedule.name,
                    swarm_id=schedule.swarm_id,
                    swarm_name=swarms[schedule.swarm_id].name,
                    detail=_first_line(detail),
                )
            )

        admin = not is_personal(user) and user.has_role_at_least("admin")
        for swarm in swarms.values():
            if swarm.sponsor_id or _legacy(swarm):
                continue
            if not admin and not access.at_least(level(swarm.id), "own"):
                continue
            found.append(
                Item(
                    key=f"swarm_no_sponsor:{swarm.id}",
                    kind="swarm_no_sponsor",
                    severity=LOW,
                    at=_aware(swarm.updated_at),
                    target_id=swarm.id,
                    swarm_id=swarm.id,
                    swarm_name=swarm.name,
                )
            )

    keys = (
        await session.scalars(
            select(ApiKey).where(
                ApiKey.org_id == user.org_id,
                ApiKey.user_id == user.user_id,
                ApiKey.revoked_at.is_(None),
                ApiKey.expires_at <= now + timedelta(days=KEY_WARNING_DAYS),
                ApiKey.expires_at >= now - timedelta(days=EXPIRED_KEY_DAYS),
            )
        )
    ).all()
    for key in keys:
        expires = _aware(key.expires_at)
        expired = expires <= now
        found.append(
            Item(
                key=f"api_key_expiring:{key.id}:{_stamp(expires)}",
                kind="api_key_expiring",
                severity=HIGH if expired else MEDIUM,
                at=expires,
                target_id=key.id,
                name=key.name,
                extra={"prefix": key.prefix, "expired": "true" if expired else "false"},
            )
        )

    hidden = await dismissed_keys(session, user)
    shown = [item for item in found if item.key not in hidden]
    # Most pressing first; within a severity, newest first.
    shown.sort(key=lambda i: i.at, reverse=True)
    shown.sort(key=lambda i: _ORDER[i.severity])
    return shown


async def dismiss(session: AsyncSession, user: AuthContext, key: str) -> None:
    """Hides one item for this person in this space. Clearing it twice is
    fine. Old clearings are forgotten on the way."""
    now = datetime.now(timezone.utc)
    await session.execute(
        delete(AttentionDismissal).where(
            AttentionDismissal.user_id == user.user_id,
            AttentionDismissal.dismissed_at < now - timedelta(days=DISMISSAL_DAYS),
        )
    )
    session.add(
        AttentionDismissal(org_id=user.org_id, user_id=user.user_id, item_key=key, dismissed_at=now)
    )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()


async def restore(session: AsyncSession, user: AuthContext) -> int:
    """Shows everything this person cleared in this space again."""
    result = await session.execute(
        delete(AttentionDismissal).where(
            AttentionDismissal.org_id == user.org_id,
            AttentionDismissal.user_id == user.user_id,
        )
    )
    await session.commit()
    return int(getattr(result, "rowcount", 0) or 0)
