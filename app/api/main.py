"""The API/SaaS layer's FastAPI app (Phase 2 + 3 + 4).

Run with: uvicorn app.api.main:app
Requires a running Postgres (see docker-compose.api.yml — migrate with
`alembic upgrade head`), a running self-hosted Temporal server + worker
(see docker-compose.temporal.yml and app/durable/worker.py), and a
running self-hosted Zitadel instance (see docker-compose.yml) as the OIDC
issuer — see app/api/auth.py and README.md's "Auth & multi-tenancy"
section for the Zitadel-side setup (Project, roles, orgs).

app/api/routers/webhooks.py's routes don't go through Zitadel auth at
all — the caller there is GitHub, Slack, or another external system, not
a human with a login; see that module's own docstring for how each kind
authenticates itself instead.
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text
from temporalio.client import Client

from app.api import alert_mail, api_key_owners, signup, signup_guard
from app.api import api_keys as api_key_store
from app.api.auth import (
    SYSTEM_ADMIN_ROLE,
    AuthContext,
    get_current_user,
    warn_if_system_admin_unscoped,
)
from app.api.config import get_settings
from app.api.db import get_session_factory
from app.api.ratelimit import limit_api_requests
from app.api.routers import (
    access,
    account,
    admin,
    admin_integrations,
    admin_system,
    api_keys,
    attention,
    collab,
    connections,
    deployment,
    mail,
    members,
    model_credentials,
    org_collab,
    org_identity,
    runs,
    schedules,
    security,
    swarms,
    teams,
    tools,
    web,
    webhooks,
)
from app.api.routers import integrations as integrations_router
from app.api.routers import me as me_router
from app.api.routers import signup as signup_router
from app.observability import configure_logging, instrument_fastapi, setup_telemetry
from app.observability.http import RequestContextMiddleware
from app.security.headers import SecurityHeadersMiddleware

logger = logging.getLogger(__name__)

# How long /readyz waits on each dependency before calling it unavailable.
READINESS_TIMEOUT_SECONDS = 3.0

# Phase 6: JSON log lines (with the request id and trace id) and, when
# an OTLP endpoint is configured, traces and metrics. Phase 5's
# redaction of credential-looking values in every log line comes with
# configure_logging (app/security/redaction.py).
SERVICE_NAME = "swarmforge-api"
configure_logging(SERVICE_NAME)
setup_telemetry(SERVICE_NAME)
warn_if_system_admin_unscoped()
api_key_owners.warn_if_unchecked()


@contextlib.asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    # Keeps who may sign in to Grafana and the Temporal UI in step with
    # who holds system_admin (app/api/routers/admin.py).
    settings = get_settings()
    interval = settings.system_admin_sync_seconds
    tasks = []
    if interval > 0:
        tasks.append(asyncio.create_task(admin.system_admin_sync_loop(interval)))
    # Revokes personal API keys nobody uses whose owner Zitadel no longer
    # allows (app/api/api_keys.py); keys in use are checked per request.
    if settings.api_key_sweep_minutes > 0:
        tasks.append(
            asyncio.create_task(
                api_key_store.sweep_loop(
                    get_session_factory(),
                    timedelta(minutes=settings.api_key_sweep_minutes),
                    timedelta(hours=settings.api_key_idle_hours),
                )
            )
        )
    # Removes sign-ups whose invitation nobody opened in time
    # (app/api/signup_guard.py); only while sign-up is on.
    if settings.signup_enabled and settings.signup_unverified_hours > 0:

        async def user_state(user_id: str) -> str | None:
            return await signup.user_state(settings, user_id)

        async def remove(kind: str, user_id: str | None, org_id: str | None) -> bool:
            return await signup.remove_unfinished(settings, kind, user_id, org_id)

        tasks.append(
            asyncio.create_task(
                signup_guard.sweep_loop(
                    get_session_factory(), settings, user_state=user_state, remove=remove
                )
            )
        )
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


app = FastAPI(title="SwarmForge Studio API", version="0.1.0", lifespan=lifespan)
app.add_middleware(RequestContextMiddleware)
if get_settings().security_headers:
    app.add_middleware(
        SecurityHeadersMiddleware, hsts_max_age_seconds=get_settings().hsts_max_age_seconds
    )
app.include_router(swarms.router)
app.include_router(runs.router)
app.include_router(attention.router)
app.include_router(schedules.router)
app.include_router(teams.router)
app.include_router(access.swarm_router)
app.include_router(access.router)
app.include_router(connections.router)
app.include_router(model_credentials.router)
app.include_router(api_keys.router)
app.include_router(mail.router)
app.include_router(members.router)
app.include_router(org_identity.router)
app.include_router(webhooks.router)
app.include_router(integrations_router.router)
app.include_router(integrations_router.public_router)
app.include_router(collab.router)
app.include_router(org_collab.router)
app.include_router(security.router)
app.include_router(deployment.router)
app.include_router(admin.router)
app.include_router(admin_system.router)
app.include_router(admin_integrations.router)
app.include_router(alert_mail.router)
app.include_router(me_router.router)
app.include_router(account.router)
app.include_router(signup_router.router)
app.include_router(tools.router)
app.include_router(web.router)
instrument_fastapi(app)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    """Liveness: the process is up and serving. Deliberately touches no
    dependency, so a Postgres or Temporal outage never gets the API
    process itself restarted — that's what /readyz is for.
    """
    return {"status": "ok"}


async def _check_postgres() -> None:
    async with get_session_factory()() as session:
        await session.execute(text("SELECT 1"))


async def _check_temporal() -> None:
    client = await Client.connect(get_settings().temporal_address)
    if not await client.service_client.check_health():
        raise RuntimeError("Temporal reported itself unhealthy")


READINESS_CHECKS: dict[str, Callable[[], Awaitable[None]]] = {
    "postgres": _check_postgres,
    "temporal": _check_temporal,
}


async def _run_check(name: str, check: Callable[[], Awaitable[None]]) -> bool:
    try:
        await asyncio.wait_for(check(), timeout=READINESS_TIMEOUT_SECONDS)
        return True
    except Exception:
        # Logged, not returned: this endpoint is unauthenticated, so the
        # response says only which dependency is down, never why.
        logger.exception("readiness check %r failed", name)
        return False


@app.get("/readyz")
async def readyz() -> JSONResponse:
    """Readiness: can this instance actually serve requests right now?
    Checks Postgres and Temporal in parallel; 200 if both answer, 503
    (with which one didn't) otherwise — for a load balancer or
    orchestrator to stop sending traffic until they're back.
    """
    names = list(READINESS_CHECKS)
    results = await asyncio.gather(*(_run_check(n, READINESS_CHECKS[n]) for n in names))
    checks = {name: "ok" if ok else "unavailable" for name, ok in zip(names, results, strict=True)}
    ready = all(results)
    return JSONResponse(
        status_code=200 if ready else 503,
        content={"status": "ok" if ready else "unavailable", "checks": checks},
    )


@app.get("/v1/me", dependencies=[Depends(limit_api_requests)])
async def me(user: AuthContext = Depends(get_current_user)) -> dict[str, object]:
    return {
        "user_id": user.user_id,
        "org_id": user.org_id,
        "roles": sorted(user.roles - {SYSTEM_ADMIN_ROLE}),
        "system_admin": user.system_admin,
    }
