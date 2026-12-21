"""Personal service connections (Phase 8): "Connect to Slack",
"Connect to Confluence", ... for every signed-in user.

These routes need a valid token and nothing more — no org role — so a
user who holds no role in any org can still connect their own accounts.
Everything is scoped to the caller's own user id.

Two routes are called by the services, not by a user, so they don't use
bearer auth:
- `GET /v1/integrations/{provider}/callback` — the browser comes back
  here from the service's consent screen; the single-use `state` from
  the connect step identifies the user. It answers with a one-time
  `confirm_token`, and the connection is saved only once that same user
  sends it to `POST /v1/me/integrations/confirm` with their own sign-in
  (see `app.integrations.service.hold_for_confirmation` for why).
- `POST /v1/integrations/slack/events` — Slack's Events API, verified by
  the Slack app's signing secret.
"""

import json
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import AuthContext, get_current_user
from app.api.db import get_session
from app.api.ratelimit import limit_api_requests, limit_webhook_requests
from app.connectors import verify_slack_signature
from app.integrations import service
from app.integrations.base import (
    IntegrationProvider,
    OAuthExchangeError,
    ProviderNotConfiguredError,
)
from app.integrations.config import get_integration_settings, refresh_integration_apps
from app.integrations.registry import UnknownProviderError, all_providers, get_provider
from app.integrations.schemas import (
    ConnectConfirm,
    ConnectStart,
    ConnectStarted,
    IntegrationUpdateRead,
    ProviderRead,
    SyncResult,
    TokenConnect,
    UserConnectionRead,
)
from app.security.audit import audit_user_action


# Signed-in routes count against the caller's rate limit like every other
# /v1 route (an org-less user counts against their personal scope); the
# two routes the services call count against the webhook limit instead.
async def _integration_apps() -> None:
    """The system admin's integration settings, read again when stale."""
    await refresh_integration_apps()


router = APIRouter(
    tags=["integrations"],
    dependencies=[Depends(limit_api_requests), Depends(_integration_apps)],
)
public_router = APIRouter(
    tags=["integrations"],
    dependencies=[Depends(limit_webhook_requests), Depends(_integration_apps)],
)

# Same paging convention as the other list endpoints (app/api/routers/swarms.py).
TOTAL_COUNT_HEADER = "X-Total-Count"


def _provider_or_404(name: str) -> IntegrationProvider:
    try:
        return get_provider(name)
    except UnknownProviderError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/v1/integrations/providers", response_model=list[ProviderRead])
async def list_providers(
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(get_current_user),
) -> list[ProviderRead]:
    connected = {c.provider for c in await service.list_connections(session, user.user_id)}
    from app.integrations.org_settings import settings_for

    org = await settings_for(session, user.org_id)
    return [
        ProviderRead(
            name=p.name,
            display_name=p.display_name,
            configured=(
                p.configured_for(user.org_id, org) if p.needs_org_settings else p
            ).is_available(),
            supports_events=p.supports_events,
            supports_sync=p.supports_sync,
            tools=list(p.tool_names),
            connected=p.name in connected,
            token_connect=p.supports_token,
        )
        for p in all_providers()
    ]


async def _org_allows(session: AsyncSession, user: AuthContext, provider: str) -> None:
    """An org that turned off every tool a provider gives can't have its
    members connect it in its space (app/api/routers/org_collab.py)."""
    from app.api.routers.org_collab import settings_for

    disabled = set((await settings_for(session, user.org_id)).get("disabled_tools") or [])
    tools = [t.id for t in get_provider(provider).collab_tools()]
    if tools and all(t in disabled for t in tools):
        raise HTTPException(
            status_code=403,
            detail=f"your organization turned {get_provider(provider).display_name} off",
        )


@router.post("/v1/me/integrations/{provider}/connect", response_model=ConnectStarted)
async def start_connect(
    provider: str,
    request: Request,
    data: ConnectStart | None = None,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(get_current_user),
) -> ConnectStarted:
    _provider_or_404(provider)
    await _org_allows(session, user, provider)
    redirect_after = data.redirect_after if data else None
    try:
        authorize_url, expires_at = await service.start_connect(
            session, user.user_id, user.org_id, provider, redirect_after
        )
    except ProviderNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except service.RedirectNotAllowedError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await audit_user_action(
        request,
        user,
        "integration.connect_start",
        resource_type="integration",
        resource_id=provider,
    )
    return ConnectStarted(provider=provider, authorize_url=authorize_url, expires_at=expires_at)


@router.post("/v1/me/integrations/{provider}/token", response_model=UserConnectionRead)
async def connect_with_token(
    provider: str,
    data: TokenConnect,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(get_current_user),
) -> UserConnectionRead:
    """Connects the person's own account with an API token they made,
    without the OAuth app (Atlassian). The token is stored encrypted like
    any other and is never logged or audited."""
    found = _provider_or_404(provider)
    if not found.supports_token:
        raise HTTPException(status_code=404, detail=f"{found.display_name} takes no API token")
    if found.is_disabled():
        raise HTTPException(
            status_code=503,
            detail=f"{found.display_name} is turned off on this server by a system admin",
        )
    await _org_allows(session, user, provider)
    try:
        tokens, account = await found.connect_with_token(data.site, data.email, data.api_token)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OAuthExchangeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    connection = await service.save_connection(
        session, user.user_id, user.org_id, provider, tokens, account
    )
    await audit_user_action(
        request,
        user,
        "integration.connect",
        resource_type="integration",
        resource_id=connection.id,
        details={
            "provider": provider,
            "method": "api_token",
            "site": account.config.get("site_url"),
            "products": account.config.get("products"),
        },
    )
    return UserConnectionRead.model_validate(connection)


def _finish(redirect_after: str | None, payload: dict, status_code: int) -> Response:
    if redirect_after:
        separator = "&" if "?" in redirect_after else "?"
        query = urlencode({k: v for k, v in payload.items() if isinstance(v, str)})
        return RedirectResponse(f"{redirect_after}{separator}{query}", status_code=303)
    return JSONResponse(payload, status_code=status_code)


@public_router.get("/v1/integrations/{provider}/callback")
async def oauth_callback(
    provider: str,
    state: str = Query(...),
    code: str | None = Query(None),
    error: str | None = Query(None),
    session: AsyncSession = Depends(get_session),
) -> Response:
    _provider_or_404(provider)
    try:
        pending = await service.consume_state(session, provider, state)
    except service.InvalidStateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    redirect_after = pending.redirect_after
    result: dict = {"integration": provider}
    if error or not code:
        await service.discard(session, pending)
        result.update(status="error", error=error or "missing code")
        return _finish(redirect_after, result, 400)
    try:
        confirm_token, account = await service.hold_for_confirmation(session, pending, code)
    except OAuthExchangeError as exc:
        result.update(status="error", error=str(exc))
        return _finish(redirect_after, result, 502)
    result.update(status="confirm", confirm_token=confirm_token, account_name=account.account_name)
    return _finish(redirect_after, result, 200)


@router.post("/v1/me/integrations/confirm", response_model=UserConnectionRead)
async def confirm_connect(
    data: ConnectConfirm,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(get_current_user),
) -> UserConnectionRead:
    try:
        connection = await service.confirm_connect(session, user.user_id, data.confirm_token)
    except service.ConnectionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await audit_user_action(
        request,
        user,
        "integration.connect",
        resource_type="integration",
        resource_id=connection.id,
        details={"provider": connection.provider, "scopes": list(connection.scopes or [])},
    )
    return UserConnectionRead.model_validate(connection)


@router.get("/v1/me/integrations", response_model=list[UserConnectionRead])
async def list_my_connections(
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(get_current_user),
) -> list[UserConnectionRead]:
    connections = await service.list_connections(session, user.user_id)
    return [UserConnectionRead.model_validate(c) for c in connections]


@router.delete("/v1/me/integrations/{connection_id}", status_code=204)
async def disconnect(
    connection_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(get_current_user),
) -> None:
    try:
        await service.delete_connection(session, user.user_id, connection_id)
    except service.ConnectionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await audit_user_action(
        request,
        user,
        "integration.disconnect",
        resource_type="integration",
        resource_id=connection_id,
    )


@router.post("/v1/me/integrations/{connection_id}/sync", response_model=SyncResult)
async def sync(
    connection_id: str,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(get_current_user),
) -> SyncResult:
    try:
        added = await service.sync_connection(session, user.user_id, connection_id)
    except service.ConnectionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except NotImplementedError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (service.ConnectionExpiredError, OAuthExchangeError) as exc:
        raise HTTPException(status_code=409, detail=f"{exc}; reconnect the service") from exc
    return SyncResult(new_updates=added)


@router.get("/v1/me/updates", response_model=list[IntegrationUpdateRead])
async def list_my_updates(
    response: Response,
    provider: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(get_current_user),
) -> list[IntegrationUpdateRead]:
    updates = await service.list_updates(session, user.user_id, provider, limit, offset)
    response.headers[TOTAL_COUNT_HEADER] = str(
        await service.count_updates(session, user.user_id, provider)
    )
    return [IntegrationUpdateRead.model_validate(u) for u in updates]


@public_router.post("/v1/integrations/slack/events")
async def slack_events(request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    settings = get_integration_settings()
    signing_secret = settings.slack_signing_secret
    if not signing_secret or "slack" in settings.disabled_providers:
        raise HTTPException(status_code=503, detail="Slack events aren't configured")
    body = await request.body()
    if not verify_slack_signature(
        body,
        request.headers.get("X-Slack-Request-Timestamp"),
        request.headers.get("X-Slack-Signature"),
        signing_secret,
    ):
        raise HTTPException(status_code=401, detail="bad Slack signature")
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="body is not JSON") from exc
    if payload.get("type") == "url_verification":
        return JSONResponse({"challenge": payload.get("challenge", "")})
    await service.record_slack_event(session, payload)
    return Response(status_code=200)
