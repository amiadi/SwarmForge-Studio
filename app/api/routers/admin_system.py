"""The system area's own reads (`/v1/admin/*`), for the web interface's
admin mode (/app/system, docs/manual/12-admin-area.md):

- `GET /v1/admin/stats`: the whole deployment's use over a window of
  days: runs and their outcome, tokens and estimated cost, day by day,
  the busiest spaces and models, and how many organizations, users,
  swarms and schedules there are;
- `GET /v1/admin/orgs`: every organization, with its use in the last
  30 days, so a system admin sees which are active and which are idle;
- `GET /v1/admin/versions`: what each part runs (SwarmForge, Postgres,
  Temporal, Zitadel, Grafana) next to the version this release installs;
- `GET /v1/admin/deployment`: the addresses the deployment answers on
  and each tool's console, which `/admin/deployment` used to show.

Only system admins may call these (an org admin gets 403). They only
read: nothing here changes the deployment. Counts come from this
server's own tables, never from run content; organization names and the
user count come from Zitadel and are left out (with a note) when its
settings account isn't set up.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import logging
import os
import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import case, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.common import AdminNotConfigured, UpstreamError
from app.admin.grafana import configured as grafana_configured
from app.admin.schemas import (
    AlertMailSet,
    AlertMailStatus,
    ComponentVersion,
    InstanceDomain,
    MailCheck,
    MailChecked,
    MailUpdate,
    StatDay,
    StatModel,
    StatSpace,
    StatTotals,
    StatWindow,
    SystemDeployment,
    SystemOrg,
    SystemOrgs,
    SystemStats,
    SystemVersions,
)
from app.admin.zitadel import admin_configured
from app.api import alert_mail
from app.api.auth import PERSONAL_ORG_PREFIX, AuthContext, require_system_admin
from app.api.config import get_settings
from app.api.db import get_session_factory
from app.api.models import Run, RunStatus, RunUsage, Schedule, SwarmDefinition
from app.api.ratelimit import limit_api_requests
from app.api.routers import admin as admin_tools
from app.security.audit import OUTCOME_FAILURE, OUTCOME_SUCCESS, audit_user_action
from app.tools import mail as mail_tools

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/v1/admin",
    tags=["admin"],
    dependencies=[Depends(limit_api_requests)],
)

_system_admin = require_system_admin()
T = TypeVar("T")
_TIMEOUT = 5.0
_VALUES = Path(__file__).resolve().parents[3] / "deploy" / "helm" / "swarmforge" / "values.yaml"


async def _quietly(call: Callable[[], Awaitable[T]]) -> tuple[T | None, str | None]:
    """A tool's answer, or None and a short reason: one tool that's down
    mustn't hide what this server knows by itself."""
    try:
        return await asyncio.wait_for(call(), timeout=_TIMEOUT), None
    except AdminNotConfigured as exc:
        return None, str(exc)
    except UpstreamError as exc:
        return None, str(exc)
    except Exception as exc:  # noqa: BLE001
        logger.info("system area: a tool check failed: %s", type(exc).__name__)
        return None, type(exc).__name__


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"unknown time zone {name!r}") from exc


def _is_personal(org_id: str) -> bool:
    return org_id.startswith(PERSONAL_ORG_PREFIX)


def _tokens(row: Any) -> int:
    return int(row.input_tokens or 0) + int(row.output_tokens or 0)


async def _org_names() -> tuple[dict[str, dict[str, Any]], str | None]:
    if not admin_configured(get_settings()):
        return {}, (
            "organization names and the user count need Zitadel's settings account "
            "(re-run ./install.sh to set it up)"
        )
    orgs, note = await _quietly(lambda: admin_tools.zitadel_admin().organizations())
    return {o["id"]: o for o in orgs or []}, note


# --- statistics -------------------------------------------------------------------


def _dialect(session: AsyncSession) -> str:
    bind = session.get_bind()
    return bind.dialect.name


def _day_expr(session: AsyncSession, column: Any, zone: str) -> Any:
    """The local calendar day of a timestamp, as text YYYY-MM-DD."""
    if _dialect(session) == "postgresql":
        return func.to_char(func.timezone(zone, column), "YYYY-MM-DD")
    # SQLite (tests) keeps naive UTC: days are UTC there.
    return func.strftime("%Y-%m-%d", column)


@router.get("/stats", response_model=SystemStats)
async def stats(
    days: int = Query(14, ge=1, le=90),
    tz: str = Query("UTC", max_length=64),
    user: AuthContext = Depends(_system_admin),
) -> SystemStats:
    zone = _zone(tz)
    now = datetime.now(timezone.utc)
    local_today = now.astimezone(zone).date()
    first_day = local_today - timedelta(days=days - 1)
    since = datetime.combine(first_day, datetime.min.time(), tzinfo=zone).astimezone(timezone.utc)

    async with get_session_factory()() as session:
        swarms = await session.scalar(select(func.count()).select_from(SwarmDefinition)) or 0
        schedules = (
            await session.scalar(
                select(func.count()).select_from(Schedule).where(Schedule.enabled.is_(True))
            )
            or 0
        )
        active = (
            await session.scalar(
                select(func.count())
                .select_from(Run)
                .where(Run.status.in_([RunStatus.pending, RunStatus.running]))
            )
            or 0
        )
        personal_spaces = (
            await session.scalar(
                select(func.count(func.distinct(SwarmDefinition.org_id))).where(
                    SwarmDefinition.org_id.startswith(PERSONAL_ORG_PREFIX)
                )
            )
            or 0
        )

        failed = case((Run.status == RunStatus.failed, 1), else_=0)
        succeeded = case((Run.status == RunStatus.succeeded, 1), else_=0)
        cancelled = case((Run.status == RunStatus.cancelled, 1), else_=0)
        run_day = _day_expr(session, Run.created_at, tz)
        by_day_runs = (
            await session.execute(
                select(run_day, func.count(), func.sum(failed))
                .where(Run.created_at >= since)
                .group_by(text("1"))
            )
        ).all()
        totals_row = (
            await session.execute(
                select(
                    func.count(),
                    func.sum(succeeded),
                    func.sum(failed),
                    func.sum(cancelled),
                    func.count(func.distinct(Run.org_id)),
                ).where(Run.created_at >= since)
            )
        ).one()

        use_day = _day_expr(session, RunUsage.created_at, tz)
        by_day_use = (
            await session.execute(
                select(
                    use_day,
                    func.sum(RunUsage.input_tokens).label("input_tokens"),
                    func.sum(RunUsage.output_tokens).label("output_tokens"),
                    func.sum(RunUsage.cost_usd),
                )
                .where(RunUsage.created_at >= since)
                .group_by(text("1"))
            )
        ).all()
        use_row = (
            await session.execute(
                select(
                    func.count(),
                    func.sum(RunUsage.input_tokens),
                    func.sum(RunUsage.output_tokens),
                    func.sum(RunUsage.cost_usd),
                ).where(RunUsage.created_at >= since)
            )
        ).one()

        space_runs = (
            await session.execute(
                select(Run.org_id, func.count(), func.sum(failed))
                .where(Run.created_at >= since)
                .group_by(Run.org_id)
            )
        ).all()
        space_use = (
            await session.execute(
                select(
                    RunUsage.org_id,
                    func.sum(RunUsage.input_tokens).label("input_tokens"),
                    func.sum(RunUsage.output_tokens).label("output_tokens"),
                    func.sum(RunUsage.cost_usd),
                )
                .where(RunUsage.created_at >= since)
                .group_by(RunUsage.org_id)
            )
        ).all()
        models = (
            await session.execute(
                select(
                    RunUsage.model,
                    func.count(),
                    func.sum(RunUsage.input_tokens).label("input_tokens"),
                    func.sum(RunUsage.output_tokens).label("output_tokens"),
                    func.sum(RunUsage.cost_usd),
                )
                .where(RunUsage.created_at >= since)
                .group_by(RunUsage.model)
            )
        ).all()

    names, note = await _org_names()
    org_count: int | None = None
    users: int | None = None
    if names or note is None:
        org_count = len(names)
        users, user_note = await _quietly(lambda: admin_tools.zitadel_admin().user_count())
        note = note or user_note

    runs_by_day = {r[0]: (int(r[1]), int(r[2] or 0)) for r in by_day_runs}
    use_by_day = {r[0]: (_tokens(r), float(r[3] or 0)) for r in by_day_use}
    daily = []
    for offset in range(days):
        day = (first_day + timedelta(days=offset)).isoformat()
        runs, fails = runs_by_day.get(day, (0, 0))
        tokens, cost = use_by_day.get(day, (0, 0.0))
        daily.append(
            StatDay(day=day, runs=runs, failed=fails, tokens=tokens, cost_usd=round(cost, 4))
        )

    spaces: dict[str, StatSpace] = {}
    for org_id, runs, fails in space_runs:
        spaces[org_id] = StatSpace(
            org_id=org_id,
            name=(names.get(org_id) or {}).get("name"),
            personal=_is_personal(org_id),
            runs=int(runs),
            failed=int(fails or 0),
            tokens=0,
            cost_usd=0.0,
        )
    for row in space_use:
        space = spaces.setdefault(
            row[0],
            StatSpace(
                org_id=row[0],
                name=(names.get(row[0]) or {}).get("name"),
                personal=_is_personal(row[0]),
                runs=0,
                failed=0,
                tokens=0,
                cost_usd=0.0,
            ),
        )
        space.tokens = _tokens(row)
        space.cost_usd = round(float(row[3] or 0), 4)
    top_spaces = sorted(spaces.values(), key=lambda s: (s.runs, s.tokens), reverse=True)[:10]
    top_models = sorted(
        (
            StatModel(
                model=str(row[0] or "?"),
                calls=int(row[1]),
                tokens=_tokens(row),
                cost_usd=round(float(row[4] or 0), 4),
            )
            for row in models
        ),
        key=lambda m: m.tokens,
        reverse=True,
    )[:10]

    return SystemStats(
        days=days,
        since=since.isoformat(),
        timezone=tz,
        totals=StatTotals(
            organizations=org_count,
            users=users,
            personal_spaces=int(personal_spaces),
            swarms=int(swarms),
            schedules_enabled=int(schedules),
            runs_active=int(active),
        ),
        window=StatWindow(
            runs=int(totals_row[0] or 0),
            succeeded=int(totals_row[1] or 0),
            failed=int(totals_row[2] or 0),
            cancelled=int(totals_row[3] or 0),
            active_spaces=int(totals_row[4] or 0),
            model_calls=int(use_row[0] or 0),
            input_tokens=int(use_row[1] or 0),
            output_tokens=int(use_row[2] or 0),
            cost_usd=round(float(use_row[3] or 0), 4),
        ),
        daily=daily,
        top_spaces=top_spaces,
        top_models=top_models,
        identity_note=note,
    )


# --- organizations ------------------------------------------------------------------


@router.get("/orgs", response_model=SystemOrgs)
async def organizations(user: AuthContext = Depends(_system_admin)) -> SystemOrgs:
    since = datetime.now(timezone.utc) - timedelta(days=30)
    failed = case((Run.status == RunStatus.failed, 1), else_=0)
    async with get_session_factory()() as session:
        swarms: dict[str, int] = {
            org_id: int(n)
            for org_id, n in (
                await session.execute(
                    select(SwarmDefinition.org_id, func.count()).group_by(SwarmDefinition.org_id)
                )
            ).all()
        }
        schedules: dict[str, int] = {
            org_id: int(n)
            for org_id, n in (
                await session.execute(
                    select(Schedule.org_id, func.count())
                    .where(Schedule.enabled.is_(True))
                    .group_by(Schedule.org_id)
                )
            ).all()
        }
        runs = {
            r[0]: (int(r[1]), int(r[2] or 0))
            for r in (
                await session.execute(
                    select(Run.org_id, func.count(), func.sum(failed))
                    .where(Run.created_at >= since)
                    .group_by(Run.org_id)
                )
            ).all()
        }
        last_run: dict[str, datetime | None] = {
            org_id: stamp
            for org_id, stamp in (
                await session.execute(
                    select(Run.org_id, func.max(Run.created_at)).group_by(Run.org_id)
                )
            ).all()
        }
        use = {
            r[0]: (_tokens(r), float(r[3] or 0))
            for r in (
                await session.execute(
                    select(
                        RunUsage.org_id,
                        func.sum(RunUsage.input_tokens).label("input_tokens"),
                        func.sum(RunUsage.output_tokens).label("output_tokens"),
                        func.sum(RunUsage.cost_usd),
                    )
                    .where(RunUsage.created_at >= since)
                    .group_by(RunUsage.org_id)
                )
            ).all()
        }

    names, note = await _org_names()
    platform = get_settings().platform_org_id
    ids = set(names) | {
        org_id
        for org_id in (*swarms, *schedules, *runs, *last_run, *use)
        if not _is_personal(org_id)
    }
    result = []
    for org_id in ids:
        known = names.get(org_id) or {}
        stamp = last_run.get(org_id)
        if isinstance(stamp, datetime) and stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        runs_30, failed_30 = runs.get(org_id, (0, 0))
        tokens_30, cost_30 = use.get(org_id, (0, 0.0))
        result.append(
            SystemOrg(
                id=org_id,
                name=known.get("name"),
                state=known.get("state", "unknown"),
                domain=known.get("domain"),
                created_at=known.get("created_at"),
                platform=bool(platform) and org_id == platform,
                swarms=int(swarms.get(org_id, 0)),
                schedules_enabled=int(schedules.get(org_id, 0)),
                runs_30d=runs_30,
                failed_30d=failed_30,
                tokens_30d=tokens_30,
                cost_30d=round(cost_30, 4),
                last_run_at=stamp.isoformat() if isinstance(stamp, datetime) else None,
            )
        )
    result.sort(key=lambda o: (not o.platform, -o.runs_30d, (o.name or o.id).lower()))
    return SystemOrgs(organizations=result, names_available=bool(names), note=note)


# --- versions -----------------------------------------------------------------------


def pinned_versions(path: Path = _VALUES) -> dict[str, str]:
    """What this release installs, from the Helm chart's image list (the
    same pins the Docker installer uses)."""
    wanted = {
        "postgres": "postgres",
        "temporal": "temporal",
        "zitadel": "zitadel",
        "grafana": "grafana",
    }
    pins: dict[str, str] = {}
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return pins
    for key, name in wanted.items():
        match = re.search(rf"^\s+{key}:\s*(\S+)\s*$", content, re.MULTILINE)
        if match and ":" in match.group(1):
            pins[name] = match.group(1).rsplit(":", 1)[1]
    return pins


def _same(installed: str | None, pinned: str | None) -> bool | None:
    if not installed or not pinned:
        return None
    a = installed.strip().lstrip("vV").split()[0]
    b = pinned.strip().lstrip("vV")
    return a == b or a.startswith(b + ".") or a.startswith(b + "-")


def swarmforge_version() -> str:
    try:
        return importlib.metadata.version("swarmforge-studio")
    except importlib.metadata.PackageNotFoundError:
        pyproject = Path(__file__).resolve().parents[3] / "pyproject.toml"
        try:
            match = re.search(r'^version\s*=\s*"([^"]+)"', pyproject.read_text(), re.MULTILINE)
        except OSError:
            match = None
        return match.group(1) if match else "unknown"


@router.get("/versions", response_model=SystemVersions)
async def versions(user: AuthContext = Depends(_system_admin)) -> SystemVersions:
    settings = get_settings()
    pins = pinned_versions()

    async def postgres() -> str | None:
        async with get_session_factory()() as session:
            if _dialect(session) == "postgresql":
                return str(await session.scalar(text("SHOW server_version")))
            return "sqlite " + str(await session.scalar(text("select sqlite_version()")))

    async def temporal() -> str | None:
        return await (await admin_tools.temporal_admin()).server_version()

    async def zitadel() -> str | None:
        if not admin_configured(settings):
            raise AdminNotConfigured("needs Zitadel's settings account")
        return (await admin_tools.zitadel_admin().instance())["version"]

    async def grafana() -> str | None:
        if not grafana_configured(settings):
            raise AdminNotConfigured("Grafana isn't connected to this server")
        return (await admin_tools.grafana_admin().health()).get("version")

    checks = await asyncio.gather(
        _quietly(postgres), _quietly(temporal), _quietly(zitadel), _quietly(grafana)
    )
    components = [
        ComponentVersion(
            name="swarmforge",
            installed=swarmforge_version(),
            pinned=None,
            matches=None,
        )
    ]
    for name, (installed, note) in zip(
        ("postgres", "temporal", "zitadel", "grafana"), checks, strict=True
    ):
        components.append(
            ComponentVersion(
                name=name,
                installed=installed,
                pinned=pins.get(name),
                matches=_same(installed, pins.get(name)),
                detail=note,
            )
        )
    return SystemVersions(
        components=components, build=os.environ.get("SWARMFORGE_BUILD_COMMIT") or None
    )


# --- where the deployment answers ---------------------------------------------------


@router.get("/deployment", response_model=SystemDeployment)
async def deployment(user: AuthContext = Depends(_system_admin)) -> SystemDeployment:
    from app.api.routers.deployment import _system_api_ready

    settings = get_settings()
    domains = None
    if admin_configured(settings):
        instance, _ = await _quietly(lambda: admin_tools.zitadel_admin().instance())
        if instance is not None:
            domains = [InstanceDomain(**d) for d in instance["domains"]]
    return SystemDeployment(
        trusted_issuers=settings.trusted_issuers(),
        can_add_domain_live=_system_api_ready(settings),
        add_domain_command="./scripts/dev_stack_up.sh <new-host-or-ip>",
        zitadel_domains=domains,
        consoles=admin_tools._consoles(settings),
    )


# --- system mail: trying settings before they're saved ---------------------------

# The ports mail servers take submissions on; anything else is refused, so
# this can't be used to probe other services from the server.
MAIL_PORTS = {25, 465, 587, 2525}
_TEST_SUBJECT = "SwarmForge Studio: test email"
_TEST_BODY = (
    "This is a test email from SwarmForge Studio's system mail settings.\n"
    "If it reached you, invitations and password resets can be sent from this address.\n"
)


def _mail_settings(body: MailCheck) -> mail_tools.MailSettings:
    password = body.password
    if body.gmail:
        password = "".join(password.split()) if password else None
        host = body.host or admin_tools.GMAIL_HOST
        user = body.user or body.gmail
        sender = body.sender_address or body.gmail
    else:
        host, user, sender = body.host or "", body.user or "", body.sender_address or ""
    name, _, port_text = host.rpartition(":")
    try:
        port = int(port_text)
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail="the host needs a port, like smtp.example.com:587"
        ) from exc
    if port not in MAIL_PORTS:
        raise HTTPException(
            status_code=422,
            detail=f"use a mail port ({', '.join(str(p) for p in sorted(MAIL_PORTS))})",
        )
    if user and not password:
        raise HTTPException(status_code=422, detail="give the password to try it")
    security = "tls" if port == 465 else ("starttls" if body.tls else "none")
    return mail_tools.MailSettings(
        org_id="system",
        account_id="system-mail",
        from_address=sender,
        username=user,
        password=password,
        smtp_host=name.strip("[]"),
        smtp_port=port,
        smtp_security=security,
        send_enabled=True,
        display_name=body.sender_name,
    )


def _try_mail(settings: mail_tools.MailSettings, send_to: str | None) -> tuple[bool, str | None]:
    """Signs in and, when asked, sends the test email. (sent, error)."""
    from email.message import EmailMessage
    from email.utils import formataddr

    try:
        client = mail_tools.smtp_connect(settings)
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        return False, mail_tools.describe_error(exc)
    try:
        if not send_to:
            return False, None
        message = EmailMessage()
        message["From"] = formataddr((settings.display_name or "", settings.from_address))
        message["To"] = send_to
        message["Subject"] = _TEST_SUBJECT
        message.set_content(_TEST_BODY)
        client.send_message(message, from_addr=settings.from_address, to_addrs=[send_to])
        return True, None
    except Exception as exc:  # noqa: BLE001
        return False, mail_tools.describe_error(exc)
    finally:
        try:
            client.quit()
        except Exception:  # noqa: BLE001, S110 - closing after the answer
            pass


@router.post("/mail/check", response_model=MailChecked)
async def check_mail(
    body: MailCheck, request: Request, user: AuthContext = Depends(_system_admin)
) -> MailChecked:
    settings = _mail_settings(body)
    sent, error = await asyncio.to_thread(_try_mail, settings, body.send_to)
    await audit_user_action(
        request,
        user,
        "admin.mail.check",
        outcome=OUTCOME_FAILURE if error else OUTCOME_SUCCESS,
        resource_type="mail",
        details={
            "host": f"{settings.smtp_host}:{settings.smtp_port}",
            "sender": settings.from_address,
            "test_to": body.send_to,
            "error": error,
        },
    )
    return MailChecked(ok=error is None, sent=sent, error=error)


# --- alert email that SwarmForge sends (app/api/alert_mail.py) -------------------------


async def remember_system_mail(body: MailUpdate, user_id: str | None) -> None:
    """Keeps a copy of the system mail server with its password, for alert
    email, when PUT /v1/admin/mail saved one with a password (Zitadel never
    gives it back). Best effort: system mail is saved either way."""
    if not body.password:
        return
    try:
        settings = _mail_settings(MailCheck(**body.model_dump()))
        async with get_session_factory()() as session:
            await alert_mail.save_smtp(session, settings, user_id)
    except Exception:  # noqa: BLE001 - the page can still take the password
        logger.warning("system mail: couldn't keep a copy for alert email")


@router.put("/monitoring/mail", response_model=AlertMailStatus)
async def set_alert_mail(
    body: AlertMailSet, request: Request, user: AuthContext = Depends(_system_admin)
) -> AlertMailStatus:
    """Lets SwarmForge email alerts through the system mail server: its
    settings come from Zitadel, the password from here, once. Signs in
    (and sends a test email when asked) before keeping it."""
    current = await admin_tools._read(admin_tools.zitadel_admin().mail)
    if not current:
        raise HTTPException(status_code=409, detail="set up system mail first (System mail page)")
    check = MailCheck(
        host=current["host"],
        user=current.get("user") or None,
        password=body.password,
        sender_address=current["sender_address"],
        sender_name=current.get("sender_name") or "SwarmForge Studio",
        tls=bool(current.get("tls", True)),
        send_to=body.send_to,
    )
    settings = _mail_settings(check)
    sent, error = await asyncio.to_thread(_try_mail, settings, body.send_to)
    await audit_user_action(
        request,
        user,
        "admin.monitoring.mail_update",
        outcome=OUTCOME_FAILURE if error else OUTCOME_SUCCESS,
        resource_type="alert_mail",
        details={
            "host": f"{settings.smtp_host}:{settings.smtp_port}",
            "sender": settings.from_address,
            "test_to": body.send_to,
            "error": error,
        },
    )
    if error:
        raise HTTPException(status_code=422, detail=f"couldn't sign in: {error}")
    async with get_session_factory()() as session:
        await alert_mail.save_smtp(session, settings, user.user_id)
    return AlertMailStatus(
        ready=True,
        sender=settings.from_address,
        host=f"{settings.smtp_host}:{settings.smtp_port}",
        last_sent_at=None,
        last_error=None,
    )


@router.delete("/monitoring/mail", status_code=204)
async def forget_alert_mail(request: Request, user: AuthContext = Depends(_system_admin)) -> None:
    """Forgets SwarmForge's copy of the mail server. Alerts it was emailing
    stop until it's given again (Grafana shows the failed delivery)."""
    async with get_session_factory()() as session:
        await alert_mail.forget_smtp(session, user.user_id)
    await audit_user_action(
        request, user, "admin.monitoring.mail_forget", resource_type="alert_mail"
    )
