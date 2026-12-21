"""The system admin API: `/v1/admin/*`. What a system administrator
manages for the whole deployment from SwarmForge's own UI, instead of
opening Zitadel's, Grafana's or Temporal's console:

- `GET /v1/admin/overview`: every service's health, what needs
  attention, and links to each tool's own console;
- identity (Zitadel): sign-in methods, Google and Microsoft sign-in,
  and who is a system admin;
- mail (Zitadel's mail server, for invitations and password resets);
- monitoring (Grafana): data sources, alert rules, who gets the alerts,
  named charts;
- Temporal: the namespace, its workers, and workflows (with the org
  each run belongs to), which can be cancelled or terminated.

Only system admins (`system_admin` granted in the platform org,
app/api/auth.py) may call these; an org admin gets 403. Every change is
written to the audit log (`admin.*` actions), refusals and failures
included. Secrets sent here (a client secret, a mail password, a
webhook address) are passed on to the tool and never returned or
logged.

Each part needs its tool's service credential (app/admin/*.py) and
answers 501 until it's set up; a tool that refuses or can't be reached
gives 502 with its own short message. See docs/deployment/admin-api.md.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select, text

from app.admin.common import AdminConflict, AdminNotConfigured, AdminNotFound, UpstreamError
from app.admin.grafana import SERIES, GrafanaAdmin
from app.admin.grafana import Relay as GrafanaRelay
from app.admin.grafana import configured as grafana_configured
from app.admin.schemas import (
    ActivityAction,
    AdminConsoles,
    AdminOverview,
    AlertMailStatus,
    AlertPause,
    AlertPaused,
    AlertRecipients,
    AlertRecipientsUpdate,
    AlertRule,
    AttentionItem,
    IdentityProvider,
    IdentityProviderCreate,
    IdentityRead,
    LoginSettings,
    LoginSettingsUpdate,
    MailRead,
    MailStatus,
    MailTest,
    MailTested,
    MailUpdate,
    MonitoringHealth,
    MonitoringRead,
    ResetPoint,
    Series,
    ServiceStatus,
    SystemAdminGrant,
    SystemAdminGranted,
    SystemAdminRead,
    SystemAdminSync,
    TemporalRead,
    TemporalSchedule,
    TemporalUpdate,
    WorkflowDetail,
    WorkflowPage,
    WorkflowRead,
    WorkflowReset,
    WorkflowResetDone,
    WorkflowTerminate,
)
from app.admin.temporal import TemporalAdmin
from app.admin.zitadel import MailSettings, ZitadelAdmin, admin_configured
from app.api import alert_mail
from app.api.auth import AuthContext, require_system_admin
from app.api.config import Settings, get_settings
from app.api.db import get_session_factory
from app.api.models import AlertMail, Run, Schedule, SwarmDefinition
from app.api.ratelimit import limit_api_requests
from app.security.audit import OUTCOME_DENIED, OUTCOME_FAILURE, audit_user_action

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/v1/admin",
    tags=["admin"],
    dependencies=[Depends(limit_api_requests)],
)

_system_admin = require_system_admin()
T = TypeVar("T")

GMAIL_HOST = "smtp.gmail.com:465"
_CHECK_TIMEOUT = 5.0


# --- the tools (overridden in tests) -------------------------------------------


def zitadel_admin() -> ZitadelAdmin:
    return ZitadelAdmin(get_settings())


def grafana_admin() -> GrafanaAdmin:
    return GrafanaAdmin(get_settings())


async def temporal_admin() -> TemporalAdmin:
    return await TemporalAdmin.connect(get_settings())


def _task_queue() -> str:
    from app.durable.worker import TASK_QUEUE

    return TASK_QUEUE


# --- errors and the audit log ------------------------------------------------------


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, AdminNotConfigured):
        return HTTPException(status_code=501, detail=str(exc))
    if isinstance(exc, AdminNotFound):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, AdminConflict):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=422, detail=str(exc))
    if isinstance(exc, UpstreamError):
        status = {400: 422, 404: 404, 501: 501}.get(exc.status, 502)
        return HTTPException(status_code=status, detail=str(exc))
    raise exc


_HANDLED = (AdminNotConfigured, AdminNotFound, AdminConflict, ValueError, UpstreamError)


async def _read(call: Callable[[], Awaitable[T]]) -> T:
    try:
        return await call()
    except _HANDLED as exc:
        raise _http_error(exc) from exc


async def _change(
    request: Request,
    user: AuthContext,
    action: str,
    call: Callable[[], Awaitable[T]],
    *,
    resource_type: str,
    resource_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> T:
    """Runs a change and writes it to the audit log, whatever happens."""
    try:
        result = await call()
    except _HANDLED as exc:
        error = _http_error(exc)
        await audit_user_action(
            request,
            user,
            action,
            outcome=OUTCOME_DENIED if error.status_code in (409, 422) else OUTCOME_FAILURE,
            resource_type=resource_type,
            resource_id=resource_id,
            details={**(details or {}), "status": error.status_code, "error": error.detail},
        )
        raise error from exc
    await audit_user_action(
        request,
        user,
        action,
        resource_type=resource_type,
        resource_id=resource_id,
        details=details,
    )
    return result


# --- overview --------------------------------------------------------------------


async def _check(name: str, call: Callable[[], Awaitable[ServiceStatus]]) -> ServiceStatus:
    try:
        return await asyncio.wait_for(call(), timeout=_CHECK_TIMEOUT)
    except AdminNotConfigured as exc:
        return ServiceStatus(name=name, status="not_configured", detail=str(exc))
    except Exception as exc:  # noqa: BLE001 - one broken check mustn't hide the rest
        logger.info("admin overview: %s check failed: %s", name, type(exc).__name__)
        detail = str(exc) if isinstance(exc, UpstreamError) else type(exc).__name__
        return ServiceStatus(name=name, status="unavailable", detail=detail[:300])


def _consoles(settings: Settings) -> AdminConsoles:
    issuer = (settings.zitadel_public_url or settings.zitadel_issuer).rstrip("/")
    return AdminConsoles(
        zitadel=f"{issuer}/ui/console",
        grafana=settings.grafana_url or None,
        temporal_ui=settings.temporal_ui_url or None,
    )


@router.get("/overview", response_model=AdminOverview)
async def overview(user: AuthContext = Depends(_system_admin)) -> AdminOverview:
    settings = get_settings()
    attention: list[AttentionItem] = []
    zitadel = zitadel_admin()
    grafana = grafana_admin()

    async def postgres() -> ServiceStatus:
        async with get_session_factory()() as session:
            await session.execute(text("SELECT 1"))
        return ServiceStatus(name="postgres", status="ok")

    async def temporal() -> ServiceStatus:
        admin = await temporal_admin()
        info = await admin.overview(_task_queue())
        if not info["workers"]["workflow"] or not info["workers"]["activity"]:
            attention.append(
                AttentionItem(
                    code="no_workers",
                    message="no worker is taking runs from Temporal, so new runs won't start",
                )
            )
            return ServiceStatus(name="temporal", status="degraded", detail="no workers polling")
        return ServiceStatus(
            name="temporal",
            status="ok" if info["healthy"] else "degraded",
            detail=f"{info['running_workflows']} running",
        )

    async def zitadel_check() -> ServiceStatus:
        if not await zitadel.ready():
            return ServiceStatus(name="zitadel", status="unavailable")
        admin_token = await zitadel.token_works("admin")
        members_token = await zitadel.token_works("members")
        if admin_token is None:
            attention.append(
                AttentionItem(
                    code="zitadel_admin_token_missing",
                    message="sign-in and mail settings can't be changed here until the "
                    "Zitadel settings account is set up (re-run ./install.sh)",
                )
            )
        if admin_token is False or members_token is False:
            return ServiceStatus(
                name="zitadel", status="degraded", detail="a service account token is refused"
            )
        return ServiceStatus(name="zitadel", status="ok")

    async def grafana_check() -> ServiceStatus:
        if not grafana_configured(settings):
            raise AdminNotConfigured("Grafana isn't connected to this server")
        health = await grafana.health()
        broken = [n for n, d in health["datasources"].items() if d["status"] != "ok"]
        recipients = await grafana.recipients()
        if not recipients["in_use"]:
            attention.append(
                AttentionItem(
                    code="alerts_no_recipient",
                    message="alerts go to no one: set who gets them under monitoring",
                )
            )
        firing = [a["title"] for a in await grafana.alerts() if a["firing"]]
        for title in firing:
            attention.append(AttentionItem(code="alert_firing", message=title))
        if health["grafana"] != "ok":
            return ServiceStatus(name="grafana", status="unavailable")
        if broken:
            return ServiceStatus(
                name="grafana", status="degraded", detail=f"not working: {', '.join(broken)}"
            )
        return ServiceStatus(name="grafana", status="ok", detail=health.get("version"))

    async def mail() -> ServiceStatus:
        current = await zitadel.mail()
        if current is None or not current["active"]:
            attention.append(
                AttentionItem(
                    code="no_mail",
                    message="no mail server: invitations are handed out as links and "
                    "password resets can't be emailed",
                )
            )
            return ServiceStatus(name="mail", status="not_configured")
        return ServiceStatus(name="mail", status="ok", detail=current["host"])

    # Without the system's real address, nobody can connect Slack or
    # Confluence: the services would send people back to localhost.
    from app.integrations.config import (
        DEFAULT_PUBLIC_BASE_URL,
        get_integration_settings,
        refresh_integration_apps,
    )

    await refresh_integration_apps()
    if get_integration_settings().public_base_url == DEFAULT_PUBLIC_BASE_URL:
        attention.append(
            AttentionItem(
                code="no_public_address",
                message="the system's address isn't set, so people can't connect Slack or "
                "Confluence: set it under integrations",
            )
        )

    services = await asyncio.gather(
        _check("postgres", postgres),
        _check("temporal", temporal),
        _check("zitadel", zitadel_check),
        _check("grafana", grafana_check),
        _check("mail", mail),
    )
    return AdminOverview(
        services=[ServiceStatus(name="api", status="ok"), *services],
        attention=attention,
        consoles=_consoles(settings),
    )


# --- identity -------------------------------------------------------------------


@router.get("/identity", response_model=IdentityRead)
async def get_identity(user: AuthContext = Depends(_system_admin)) -> IdentityRead:
    if not admin_configured(get_settings()):
        return IdentityRead(settings_configured=False, login=None, providers=None)
    zitadel = zitadel_admin()
    login = await _read(zitadel.login_policy)
    providers = await _read(zitadel.identity_providers)
    return IdentityRead(
        settings_configured=True,
        login=LoginSettings(**login),
        providers=[IdentityProvider(**p) for p in providers],
    )


@router.patch("/identity/login", response_model=LoginSettings)
async def update_login(
    body: LoginSettingsUpdate,
    request: Request,
    user: AuthContext = Depends(_system_admin),
) -> LoginSettings:
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise HTTPException(status_code=422, detail="nothing to change")
    zitadel = zitadel_admin()
    result = await _change(
        request,
        user,
        "admin.identity.login_update",
        lambda: zitadel.update_login_policy(changes),
        resource_type="login_settings",
        details={"changes": changes},
    )
    return LoginSettings(**result)


@router.post("/identity/providers", response_model=IdentityProvider, status_code=201)
async def add_provider(
    body: IdentityProviderCreate,
    request: Request,
    user: AuthContext = Depends(_system_admin),
) -> IdentityProvider:
    name = body.name or {"google": "Google", "microsoft": "Microsoft"}[body.kind]
    zitadel = zitadel_admin()

    async def add() -> str:
        return await zitadel.add_identity_provider(
            body.kind,
            name,
            body.client_id,
            body.client_secret,
            tenant=body.tenant,
            auto_create_users=body.auto_create_users,
        )

    idp_id = await _change(
        request,
        user,
        "admin.identity.provider_add",
        add,
        resource_type="identity_provider",
        details={"kind": body.kind, "name": name},
    )
    return IdentityProvider(
        id=idp_id, name=name, kind=body.kind, state="active", on_login_page=True
    )


@router.delete("/identity/providers/{idp_id}", status_code=204)
async def remove_provider(
    idp_id: str, request: Request, user: AuthContext = Depends(_system_admin)
) -> None:
    zitadel = zitadel_admin()
    await _change(
        request,
        user,
        "admin.identity.provider_remove",
        lambda: zitadel.remove_identity_provider(idp_id),
        resource_type="identity_provider",
        resource_id=idp_id,
    )


# --- system admins -------------------------------------------------------------------


@router.get("/system-admins", response_model=list[SystemAdminRead])
async def list_system_admins(user: AuthContext = Depends(_system_admin)) -> list[SystemAdminRead]:
    admins = await _read(zitadel_admin().system_admins)
    return [SystemAdminRead(**vars(a)) for a in admins]


@router.post("/system-admins", response_model=SystemAdminGranted, status_code=201)
async def grant_system_admin(
    body: SystemAdminGrant, request: Request, user: AuthContext = Depends(_system_admin)
) -> SystemAdminGranted:
    zitadel = zitadel_admin()
    user_id, changed = await _change(
        request,
        user,
        "admin.system_admin.grant",
        lambda: zitadel.grant_system_admin(user_id=body.user_id, email=body.email),
        resource_type="system_admin",
        resource_id=body.user_id or body.email,
    )
    return SystemAdminGranted(user_id=user_id, changed=changed)


@router.delete("/system-admins/{user_id}", status_code=204)
async def revoke_system_admin(
    user_id: str, request: Request, user: AuthContext = Depends(_system_admin)
) -> None:
    if user_id == user.user_id:
        await audit_user_action(
            request,
            user,
            "admin.system_admin.revoke",
            outcome=OUTCOME_DENIED,
            resource_type="system_admin",
            resource_id=user_id,
            details={"status": 409, "error": "can't remove yourself"},
        )
        raise HTTPException(
            status_code=409,
            detail="you can't take away your own system admin role; ask another system admin",
        )
    zitadel = zitadel_admin()
    await _change(
        request,
        user,
        "admin.system_admin.revoke",
        lambda: zitadel.revoke_system_admin(user_id),
        resource_type="system_admin",
        resource_id=user_id,
    )


@router.post("/system-admins/sync", response_model=SystemAdminSync)
async def sync_system_admins(
    request: Request, user: AuthContext = Depends(_system_admin)
) -> SystemAdminSync:
    zitadel = zitadel_admin()
    result = await _change(
        request,
        user,
        "admin.system_admin.sync",
        zitadel.sync_system_admins,
        resource_type="system_admin",
    )
    return SystemAdminSync(added=result.added, removed=result.removed)


# --- mail ----------------------------------------------------------------------------


@router.get("/mail", response_model=MailStatus)
async def get_mail(user: AuthContext = Depends(_system_admin)) -> MailStatus:
    if not admin_configured(get_settings()):
        return MailStatus(settings_configured=False, mail=None)
    current = await _read(zitadel_admin().mail)
    return MailStatus(settings_configured=True, mail=MailRead(**current) if current else None)


@router.put("/mail", response_model=MailRead)
async def set_mail(
    body: MailUpdate, request: Request, user: AuthContext = Depends(_system_admin)
) -> MailRead:
    password = body.password
    if body.gmail:
        # Google shows an app password in groups of four; the spaces
        # aren't part of it.
        password = "".join(password.split()) if password else None
        mail = MailSettings(
            host=body.host or GMAIL_HOST,
            user=body.user or body.gmail,
            password=password,
            sender_address=body.sender_address or body.gmail,
            sender_name=body.sender_name,
            reply_to=body.reply_to or "",
            tls=body.tls,
        )
    else:
        mail = MailSettings(
            host=body.host or "",
            user=body.user or "",
            password=password,
            sender_address=body.sender_address or "",
            sender_name=body.sender_name,
            reply_to=body.reply_to or "",
            tls=body.tls,
        )
    zitadel = zitadel_admin()
    current = await _change(
        request,
        user,
        "admin.mail.update",
        lambda: zitadel.set_mail(mail),
        resource_type="mail",
        details={"host": mail.host, "sender": mail.sender_address, "password_set": bool(password)},
    )
    # Alert email (app/api/alert_mail.py) goes through the same server, and
    # Zitadel never gives the password back: keep a copy now.
    from app.api.routers.admin_system import remember_system_mail

    await remember_system_mail(body, user.user_id)
    return MailRead(**current)


@router.post("/mail/test", response_model=MailTested)
async def test_mail(
    body: MailTest, request: Request, user: AuthContext = Depends(_system_admin)
) -> MailTested:
    zitadel = zitadel_admin()
    sent = await _change(
        request,
        user,
        "admin.mail.test",
        lambda: zitadel.test_mail(body.to),
        resource_type="mail",
        details={"to": body.to},
    )
    message = (
        f"a test email was sent to {body.to}"
        if sent
        else "this Zitadel version can't send a test email; invite someone to check"
    )
    return MailTested(sent=sent, message=message)


@router.post("/mail/disable", response_model=MailStatus)
async def disable_mail(request: Request, user: AuthContext = Depends(_system_admin)) -> MailStatus:
    zitadel = zitadel_admin()
    await _change(request, user, "admin.mail.disable", zitadel.disable_mail, resource_type="mail")
    current = await _read(zitadel.mail)
    return MailStatus(settings_configured=True, mail=MailRead(**current) if current else None)


# --- monitoring --------------------------------------------------------------------------


async def _alert_mail() -> tuple[alert_mail.Relay, AlertMailStatus]:
    """SwarmForge's own alert email: what's kept, and its state."""
    async with get_session_factory()() as session:
        relay = await alert_mail.read(session)
        found = await session.get(AlertMail, 1)
    smtp = relay.smtp
    return relay, AlertMailStatus(
        ready=smtp is not None,
        sender=smtp.from_address if smtp else None,
        host=f"{smtp.smtp_host}:{smtp.smtp_port}" if smtp else None,
        last_sent_at=found.last_sent_at if found else None,
        last_error=found.last_error if found else None,
    )


def _with_relay(
    recipients: dict[str, Any], relay: alert_mail.Relay, status: AlertMailStatus
) -> AlertRecipients:
    result = dict(recipients)
    result.pop("relay_uid", None)
    if result.get("via_swarmforge"):
        # SwarmForge keeps the addresses; Grafana only knows its endpoint.
        result["emails"] = list(relay.recipients)
    return AlertRecipients(**result, alert_mail=status)


@router.get("/monitoring", response_model=MonitoringRead)
async def get_monitoring(user: AuthContext = Depends(_system_admin)) -> MonitoringRead:
    if not grafana_configured(get_settings()):
        return MonitoringRead(configured=False, health=None, alerts=None, recipients=None)
    grafana = grafana_admin()
    health = await _read(grafana.health)
    alerts = await _read(grafana.alerts)
    relay, status = await _alert_mail()
    recipients = await _read(lambda: grafana.recipients(relay.integration_uid))
    return MonitoringRead(
        configured=True,
        health=MonitoringHealth.model_validate(health),
        alerts=[AlertRule.model_validate(alert) for alert in alerts],
        recipients=_with_relay(recipients, relay, status),
    )


@router.put("/monitoring/recipients", response_model=AlertRecipients)
async def set_recipients(
    body: AlertRecipientsUpdate, request: Request, user: AuthContext = Depends(_system_admin)
) -> AlertRecipients:
    grafana = grafana_admin()
    relay, status = await _alert_mail()
    target = None
    if body.emails and relay.smtp is not None:
        # SwarmForge emails them: Grafana calls its endpoint with a token.
        async with get_session_factory()() as session:
            token = await alert_mail.token(session)
        target = GrafanaRelay(
            url=get_settings().alert_relay_url, token=token, uid=relay.integration_uid
        )
    result = await _change(
        request,
        user,
        "admin.monitoring.recipients_update",
        lambda: grafana.set_recipients(
            list(body.emails),
            body.slack_webhook_url,
            body.webhook_url,
            keep_slack=body.keep_slack,
            keep_webhook=body.keep_webhook,
            relay=target,
        ),
        resource_type="alert_recipients",
        details={
            "emails": list(body.emails),
            "slack_webhook": bool(body.slack_webhook_url) or body.keep_slack,
            "webhook": bool(body.webhook_url) or body.keep_webhook,
            "emails_via": "swarmforge" if target else ("grafana" if body.emails else None),
        },
    )
    async with get_session_factory()() as session:
        await alert_mail.set_recipients(
            session,
            list(body.emails) if result.get("via_swarmforge") else [],
            result.get("relay_uid"),
            user.user_id,
        )
        relay = await alert_mail.read(session)
    return _with_relay(result, relay, status)


@router.post("/monitoring/alerts/{uid}/pause", response_model=AlertPaused)
async def pause_alert(
    uid: str, body: AlertPause, request: Request, user: AuthContext = Depends(_system_admin)
) -> AlertPaused:
    grafana = grafana_admin()
    result = await _change(
        request,
        user,
        "admin.monitoring.alert_pause" if body.paused else "admin.monitoring.alert_resume",
        lambda: grafana.pause_alert(uid, body.paused),
        resource_type="alert_rule",
        resource_id=uid,
    )
    return AlertPaused(**result)


@router.get("/monitoring/series/{name}", response_model=Series)
async def get_series(
    name: str,
    minutes: int = Query(default=60, ge=5, le=60 * 24 * 7),
    user: AuthContext = Depends(_system_admin),
) -> Series:
    if name not in SERIES:
        raise HTTPException(status_code=404, detail=f"no chart named {name!r}")
    step = max(15, (minutes * 60) // 240)
    result = await _read(lambda: grafana_admin().series(name, minutes, step))
    return Series(**result)


# --- temporal ----------------------------------------------------------------------------


async def _temporal() -> TemporalAdmin:
    return await _read(temporal_admin)


@router.get("/temporal", response_model=TemporalRead)
async def get_temporal(user: AuthContext = Depends(_system_admin)) -> TemporalRead:
    admin = await _temporal()
    return TemporalRead(**await _read(lambda: admin.overview(_task_queue())))


@router.patch("/temporal", response_model=TemporalRead)
async def update_temporal(
    body: TemporalUpdate, request: Request, user: AuthContext = Depends(_system_admin)
) -> TemporalRead:
    admin = await _temporal()
    await _change(
        request,
        user,
        "admin.temporal.retention_update",
        lambda: admin.set_retention(body.retention_days),
        resource_type="temporal_namespace",
        resource_id=admin.namespace,
        details={"retention_days": body.retention_days},
    )
    return TemporalRead(**await _read(lambda: admin.overview(_task_queue())))


async def _runs_by_workflow(workflow_ids: list[str]) -> dict[str, tuple[str, str]]:
    if not workflow_ids:
        return {}
    try:
        async with get_session_factory()() as session:
            rows = await session.execute(
                select(Run.temporal_workflow_id, Run.id, Run.org_id).where(
                    Run.temporal_workflow_id.in_(workflow_ids)
                )
            )
            return {wf: (run_id, org_id) for wf, run_id, org_id in rows.all() if wf}
    except Exception:  # noqa: BLE001 - the list is still useful without orgs
        logger.exception("admin workflows: couldn't read which run each workflow is")
        return {}


@router.get("/workflows", response_model=WorkflowPage)
async def list_workflows(
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    page_token: str | None = Query(default=None, max_length=2000),
    type: str | None = Query(default=None, max_length=200),
    id_prefix: str | None = Query(default=None, max_length=200),
    query: str | None = Query(default=None, max_length=500),
    user: AuthContext = Depends(_system_admin),
) -> WorkflowPage:
    admin = await _temporal()
    items, next_token = await _read(
        lambda: admin.list_workflows(
            status, limit, page_token, workflow_type=type, id_prefix=id_prefix, query=query
        )
    )
    runs = await _runs_by_workflow([i["workflow_id"] for i in items])
    result = []
    for item in items:
        run_id, org_id = runs.get(item["workflow_id"], (None, None))
        result.append(WorkflowRead(**item, swarmforge_run_id=run_id, org_id=org_id))
    return WorkflowPage(items=result, next_page_token=next_token)


@router.get("/workflows/{workflow_id}", response_model=WorkflowDetail)
async def get_workflow(
    workflow_id: str, user: AuthContext = Depends(_system_admin)
) -> WorkflowDetail:
    admin = await _temporal()
    item = await _read(lambda: admin.describe(workflow_id))
    run_id, org_id = (await _runs_by_workflow([workflow_id])).get(workflow_id, (None, None))
    return WorkflowDetail(**item, swarmforge_run_id=run_id, org_id=org_id)


@router.post("/workflows/{workflow_id}/cancel", status_code=202)
async def cancel_workflow(
    workflow_id: str, request: Request, user: AuthContext = Depends(_system_admin)
) -> dict[str, str]:
    admin = await _temporal()
    await _change(
        request,
        user,
        "admin.workflow.cancel",
        lambda: admin.cancel(workflow_id),
        resource_type="workflow",
        resource_id=workflow_id,
    )
    return {"workflow_id": workflow_id, "status": "cancel_requested"}


@router.post("/workflows/{workflow_id}/terminate", status_code=202)
async def terminate_workflow(
    workflow_id: str,
    body: WorkflowTerminate,
    request: Request,
    user: AuthContext = Depends(_system_admin),
) -> dict[str, str]:
    admin = await _temporal()
    await _change(
        request,
        user,
        "admin.workflow.terminate",
        lambda: admin.terminate(workflow_id, f"terminated by system admin: {body.reason}"),
        resource_type="workflow",
        resource_id=workflow_id,
        details={"reason": body.reason},
    )
    return {"workflow_id": workflow_id, "status": "terminated"}


@router.get("/workflows/{workflow_id}/reset-points", response_model=list[ResetPoint])
async def get_reset_points(
    workflow_id: str, user: AuthContext = Depends(_system_admin)
) -> list[ResetPoint]:
    admin = await _temporal()
    return [ResetPoint(**p) for p in await _read(lambda: admin.reset_points(workflow_id))]


@router.post("/workflows/{workflow_id}/reset", response_model=WorkflowResetDone)
async def reset_workflow(
    workflow_id: str,
    body: WorkflowReset,
    request: Request,
    user: AuthContext = Depends(_system_admin),
) -> WorkflowResetDone:
    admin = await _temporal()
    new_run_id = await _change(
        request,
        user,
        "admin.workflow.reset",
        lambda: admin.reset(workflow_id, body.event_id, f"reset by system admin: {body.reason}"),
        resource_type="workflow",
        resource_id=workflow_id,
        details={"event_id": body.event_id, "reason": body.reason},
    )
    return WorkflowResetDone(workflow_id=workflow_id, new_run_id=new_run_id)


@router.post("/workflows/{workflow_id}/activities/{activity_id}", status_code=202)
async def act_on_activity(
    workflow_id: str,
    activity_id: str,
    body: ActivityAction,
    request: Request,
    user: AuthContext = Depends(_system_admin),
) -> dict[str, str]:
    admin = await _temporal()
    await _change(
        request,
        user,
        f"admin.workflow.activity_{body.action}",
        lambda: admin.activity(workflow_id, activity_id, body.action),
        resource_type="workflow",
        resource_id=workflow_id,
        details={"activity_id": activity_id, "action": body.action},
    )
    return {"workflow_id": workflow_id, "activity_id": activity_id, "status": body.action}


_SCHEDULE_PREFIX = "swarmforge-schedule-"


@router.get("/temporal/schedules", response_model=list[TemporalSchedule])
async def list_temporal_schedules(
    user: AuthContext = Depends(_system_admin),
) -> list[TemporalSchedule]:
    admin = await _temporal()
    items = await _read(admin.schedules)
    ids = [
        i["schedule_id"].removeprefix(_SCHEDULE_PREFIX)
        for i in items
        if i["schedule_id"].startswith(_SCHEDULE_PREFIX)
    ]
    rows: dict[str, tuple[str, str, str, str]] = {}
    if ids:
        try:
            async with get_session_factory()() as session:
                found = await session.execute(
                    select(
                        Schedule.id,
                        Schedule.name,
                        Schedule.swarm_id,
                        SwarmDefinition.name,
                        Schedule.org_id,
                    )
                    .join(SwarmDefinition, SwarmDefinition.id == Schedule.swarm_id)
                    .where(Schedule.id.in_(ids))
                )
                rows = {
                    sid: (name, swarm_id, swarm, org)
                    for sid, name, swarm_id, swarm, org in found.all()
                }
        except Exception:  # noqa: BLE001 - the list is still useful without names
            logger.exception("admin schedules: couldn't read which swarm each schedule is")
    result = []
    for item in items:
        own = item["schedule_id"].removeprefix(_SCHEDULE_PREFIX)
        name, swarm_id, swarm_name, org_id = rows.get(own, (None, None, None, None))
        result.append(
            TemporalSchedule(
                **item,
                swarmforge_schedule_id=own if own in rows else None,
                name=name,
                swarm_id=swarm_id,
                swarm_name=swarm_name,
                org_id=org_id,
            )
        )
    return result


@router.post("/temporal/schedules/{schedule_id}/trigger", status_code=202)
async def trigger_temporal_schedule(
    schedule_id: str, request: Request, user: AuthContext = Depends(_system_admin)
) -> dict[str, str]:
    admin = await _temporal()
    await _change(
        request,
        user,
        "admin.temporal.schedule_trigger",
        lambda: admin.trigger_schedule(schedule_id),
        resource_type="temporal_schedule",
        resource_id=schedule_id,
    )
    return {"schedule_id": schedule_id, "status": "triggered"}


# --- keeping tool sign-in in step ------------------------------------------------------------


async def system_admin_sync_loop(interval_seconds: int) -> None:
    """Every `interval_seconds`, puts the system project's grants (who
    may sign in to Grafana and the Temporal UI) back in step with who
    holds `system_admin`, so a grant made in Zitadel's console takes
    effect with no installer run. Quiet while it isn't set up."""
    while True:
        await asyncio.sleep(interval_seconds)
        settings = get_settings()
        if not (settings.zitadel_api_token_path and settings.system_admin_org_id()):
            continue
        try:
            result = await ZitadelAdmin(settings).sync_system_admins()
        except (AdminNotConfigured, UpstreamError) as exc:
            logger.warning("system admin sync: %s", exc)
            continue
        except Exception:  # noqa: BLE001 - keep the loop alive
            logger.exception("system admin sync failed")
            continue
        if result.added or result.removed:
            logger.info(
                "system admin sync: tool sign-in given to %s, taken from %s",
                result.added or "nobody",
                result.removed or "nobody",
            )
