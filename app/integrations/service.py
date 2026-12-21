"""Database-side logic for personal service connections: the OAuth
handshake's state, storing and refreshing each user's tokens, and the
updates inbox. Every query is filtered by `user_id`; another user's
connection or update answers exactly like one that doesn't exist.
"""

import hashlib
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import Select, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.secrets import decrypt_secret, encrypt_secret
from app.integrations.base import (
    ConnectedAccount,
    IncomingUpdate,
    IntegrationProvider,
    OAuthTokens,
)
from app.integrations.config import IntegrationSettings, get_integration_settings
from app.integrations.models import IntegrationUpdate, OAuthState, UserConnection
from app.integrations.org_settings import settings_for
from app.integrations.registry import get_provider

logger = logging.getLogger(__name__)


async def provider_for(
    session: AsyncSession,
    name: str,
    org_id: str | None,
    account: ConnectedAccount | None = None,
    settings: IntegrationSettings | None = None,
) -> IntegrationProvider:
    """The provider as the person uses it in `org_id` (Microsoft signs an
    org's people in through its tenant, or its own app)."""
    provider = get_provider(name, settings)
    if provider.needs_org_settings:
        provider = provider.configured_for(org_id, await settings_for(session, org_id), account)
    return provider


# Refresh an access token this long before it actually expires, so a tool
# call partway through a run doesn't start with a token about to lapse.
REFRESH_MARGIN = timedelta(minutes=5)


class ConnectionNotFoundError(Exception):
    pass


class InvalidStateError(Exception):
    """The callback's `state` is unknown, already used, expired, or for a
    different provider."""


class RedirectNotAllowedError(Exception):
    """The page to come back to isn't on the system's address or its list
    of return addresses. The message starts with RETURN_NOT_ALLOWED, which
    the web interface looks for to explain it."""


RETURN_NOT_ALLOWED = "return address not allowed"


class ConnectionExpiredError(Exception):
    """The access token has lapsed and there's no refresh token; the user
    has to connect again."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    # SQLite (tests) hands back naive datetimes; everything here is UTC.
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _hash_state(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


def _origin(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    return parts.scheme.lower(), parts.netloc.lower()


def check_redirect_allowed(redirect_after: str, settings: IntegrationSettings) -> None:
    allowed = {_origin(entry) for entry in settings.integration_redirect_allowlist}
    # The API's own address is always allowed: the web interface lives
    # there (/app/, app/api/routers/web.py).
    allowed.add(_origin(settings.public_base_url))
    scheme, netloc = _origin(redirect_after)
    if scheme not in ("http", "https") or (scheme, netloc) not in allowed:
        raise RedirectNotAllowedError(
            f"{RETURN_NOT_ALLOWED}: {scheme}://{netloc} is neither this system's "
            f"address ({settings.public_base_url}) nor one of its return addresses. "
            "A system admin sets both on System > Integrations "
            "(or SWARMFORGE_PUBLIC_BASE_URL and SWARMFORGE_INTEGRATION_REDIRECT_ALLOWLIST)"
        )


# --- connect flow -------------------------------------------------------------


async def start_connect(
    session: AsyncSession,
    user_id: str,
    org_id: str | None,
    provider_name: str,
    redirect_after: str | None,
    settings: IntegrationSettings | None = None,
) -> tuple[str, datetime]:
    """Returns the provider's consent-screen URL for this user, and when
    the handshake expires."""
    settings = settings or get_integration_settings()
    provider = await provider_for(session, provider_name, org_id, settings=settings)
    if redirect_after is not None:
        check_redirect_allowed(redirect_after, settings)

    state = secrets.token_urlsafe(32)
    authorize_url = provider.authorize_url(state, settings.redirect_uri(provider_name))
    now = _now()
    expires_at = now + timedelta(seconds=settings.oauth_state_ttl_seconds)
    # Expired handshakes are cleaned up opportunistically here, so the
    # table can't grow without bound.
    await session.execute(delete(OAuthState).where(OAuthState.expires_at < now))
    session.add(
        OAuthState(
            state_hash=_hash_state(state),
            user_id=user_id,
            org_id=org_id,
            provider=provider_name,
            redirect_after=redirect_after,
            expires_at=expires_at,
            created_at=now,
        )
    )
    await session.commit()
    return authorize_url, expires_at


async def consume_state(session: AsyncSession, provider_name: str, state: str) -> OAuthState:
    """Looks up a pending handshake by the `state` the service sent back.
    A state works once: after the code exchange it's turned into a
    confirmation (see `hold_for_confirmation`), and an invalid one is
    deleted on sight."""
    pending = await session.get(OAuthState, _hash_state(state))
    if pending is None or pending.confirm_hash is not None:
        raise InvalidStateError("unknown or already-used state")
    expires_at = _aware(pending.expires_at)
    if pending.provider != provider_name or expires_at is None or expires_at < _now():
        await discard(session, pending)
        raise InvalidStateError("expired state, or a state for another service")
    return pending


async def discard(session: AsyncSession, pending: OAuthState) -> None:
    await session.delete(pending)
    await session.commit()


def _encrypt_tokens(tokens: OAuthTokens) -> str:
    return encrypt_secret(
        json.dumps({"access_token": tokens.access_token, "refresh_token": tokens.refresh_token})
    )


def _decrypt_tokens(connection: UserConnection) -> dict:
    return json.loads(decrypt_secret(connection.encrypted_tokens))


async def hold_for_confirmation(
    session: AsyncSession,
    pending: OAuthState,
    code: str,
    settings: IntegrationSettings | None = None,
) -> tuple[str, ConnectedAccount]:
    """Exchanges the code, then holds the result until the user who
    started the connect confirms it (`confirm_connect`).

    Why not save it straight away: the callback is a plain browser
    redirect, so nothing proves the browser that approved on Slack's page
    belongs to the user who started the connect. Without this step,
    someone could start a connect themselves, send the consent link to a
    victim, and get the victim's Slack account linked to *their own*
    SwarmForge user. The confirmation token only reaches the approving
    browser, and only works with the starting user's own sign-in, so
    both have to be the same person.

    Returns the one-time confirmation token and the account to show.
    """
    settings = settings or get_integration_settings()
    provider = await provider_for(session, pending.provider, pending.org_id, settings=settings)
    try:
        tokens, account = await provider.exchange_code(
            code, settings.redirect_uri(pending.provider)
        )
    except Exception:
        await discard(session, pending)
        raise
    confirm_token = secrets.token_urlsafe(32)
    pending.confirm_hash = _hash_state(confirm_token)
    pending.pending_result = encrypt_secret(
        json.dumps(
            {
                "access_token": tokens.access_token,
                "refresh_token": tokens.refresh_token,
                "expires_at": tokens.expires_at.isoformat() if tokens.expires_at else None,
                "scopes": list(tokens.scopes),
                "account_id": account.account_id,
                "account_name": account.account_name,
                "config": account.config,
            }
        )
    )
    pending.expires_at = _now() + timedelta(seconds=settings.oauth_state_ttl_seconds)
    await session.commit()
    return confirm_token, account


async def confirm_connect(
    session: AsyncSession, user_id: str, confirm_token: str
) -> UserConnection:
    """Saves a held connection, if `user_id` is the user who started it.
    The token is single-use whatever the outcome."""
    pending = (
        await session.scalars(
            select(OAuthState).where(OAuthState.confirm_hash == _hash_state(confirm_token))
        )
    ).first()
    if pending is None or pending.pending_result is None:
        raise ConnectionNotFoundError("unknown or already-used confirmation")
    await session.delete(pending)
    await session.commit()
    expires_at = _aware(pending.expires_at)
    if pending.user_id != user_id or expires_at is None or expires_at < _now():
        raise ConnectionNotFoundError("unknown or already-used confirmation")
    held = json.loads(decrypt_secret(pending.pending_result))
    tokens = OAuthTokens(
        access_token=held["access_token"],
        refresh_token=held["refresh_token"],
        expires_at=datetime.fromisoformat(held["expires_at"]) if held["expires_at"] else None,
        scopes=tuple(held["scopes"]),
    )
    account = ConnectedAccount(held["account_id"], held["account_name"], held["config"])
    return await save_connection(
        session, pending.user_id, pending.org_id, pending.provider, tokens, account
    )


async def save_connection(
    session: AsyncSession,
    user_id: str,
    org_id: str | None,
    provider_name: str,
    tokens: OAuthTokens,
    account: ConnectedAccount,
) -> UserConnection:
    now = _now()
    existing = (
        await session.scalars(
            select(UserConnection).where(
                UserConnection.user_id == user_id, UserConnection.provider == provider_name
            )
        )
    ).first()
    connection = existing or UserConnection(user_id=user_id, provider=provider_name, created_at=now)
    connection.org_id = org_id
    connection.account_id = account.account_id
    connection.account_name = account.account_name
    connection.config = dict(account.config)
    connection.scopes = list(tokens.scopes)
    connection.encrypted_tokens = _encrypt_tokens(tokens)
    connection.expires_at = tokens.expires_at
    connection.updated_at = now
    if existing is None:
        session.add(connection)
    await session.commit()
    await session.refresh(connection)
    return connection


# --- reading and removing connections ----------------------------------------


async def list_connections(session: AsyncSession, user_id: str) -> list[UserConnection]:
    result = await session.scalars(
        select(UserConnection)
        .where(UserConnection.user_id == user_id)
        .order_by(UserConnection.created_at)
    )
    return list(result.all())


async def get_connection(session: AsyncSession, user_id: str, connection_id: str) -> UserConnection:
    connection = await session.get(UserConnection, connection_id)
    if connection is None or connection.user_id != user_id:
        raise ConnectionNotFoundError(f"no connection with id {connection_id!r}")
    return connection


async def delete_connection(session: AsyncSession, user_id: str, connection_id: str) -> None:
    connection = await get_connection(session, user_id, connection_id)
    try:
        access_token = _decrypt_tokens(connection)["access_token"]
        provider = await provider_for(
            session, connection.provider, connection.org_id, account_of(connection)
        )
        await provider.revoke(access_token)
    except Exception:
        # Disconnecting must work even if the service is down or the
        # token is already dead; the stored copy is deleted regardless.
        logger.warning(
            "couldn't revoke %s token for connection %s",
            connection.provider,
            connection.id,
            exc_info=True,
        )
    await session.execute(
        delete(IntegrationUpdate).where(IntegrationUpdate.connection_id == connection.id)
    )
    await session.delete(connection)
    await session.commit()


def account_of(connection: UserConnection) -> ConnectedAccount:
    return ConnectedAccount(
        account_id=connection.account_id,
        account_name=connection.account_name,
        config=dict(connection.config or {}),
    )


def can_refresh(connection: UserConnection) -> bool:
    return bool(_decrypt_tokens(connection).get("refresh_token"))


async def fresh_access_token(
    session: AsyncSession, connection: UserConnection, *, force: bool = False
) -> str:
    """The connection's access token, refreshed first if it's expired or
    about to be (and the service gave us a refresh token); `force`
    refreshes it whatever its time says."""
    stored = _decrypt_tokens(connection)
    expires_at = _aware(connection.expires_at)
    if not force and (expires_at is None or expires_at - REFRESH_MARGIN > _now()):
        return str(stored["access_token"])
    if not stored.get("refresh_token"):
        raise ConnectionExpiredError(
            f"the {connection.provider} connection has expired; reconnect it"
        )
    provider = await provider_for(
        session, connection.provider, connection.org_id, account_of(connection)
    )
    tokens = await provider.refresh(stored["refresh_token"])
    connection.encrypted_tokens = _encrypt_tokens(tokens)
    connection.expires_at = tokens.expires_at
    if tokens.scopes:
        connection.scopes = list(tokens.scopes)
    connection.updated_at = _now()
    await session.commit()
    return tokens.access_token


# --- updates inbox -----------------------------------------------------------


async def record_updates(
    session: AsyncSession, connection: UserConnection, updates: list[IncomingUpdate]
) -> int:
    """Stores each update not already stored for this connection; returns
    how many were new."""
    if not updates:
        return 0
    seen = set(
        (
            await session.scalars(
                select(IntegrationUpdate.external_id).where(
                    IntegrationUpdate.connection_id == connection.id,
                    IntegrationUpdate.external_id.in_([u.external_id for u in updates]),
                )
            )
        ).all()
    )
    now = _now()
    added = 0
    for update in updates:
        if update.external_id in seen:
            continue
        seen.add(update.external_id)
        session.add(
            IntegrationUpdate(
                user_id=connection.user_id,
                connection_id=connection.id,
                provider=connection.provider,
                external_id=update.external_id[:255],
                event_type=update.event_type[:100],
                summary=update.summary,
                payload=update.payload,
                occurred_at=update.occurred_at,
                received_at=now,
            )
        )
        added += 1
    await session.commit()
    return added


def _updates_query(user_id: str, provider: str | None) -> Select[Any]:
    query = select(IntegrationUpdate).where(IntegrationUpdate.user_id == user_id)
    if provider:
        query = query.where(IntegrationUpdate.provider == provider)
    return query


async def list_updates(
    session: AsyncSession,
    user_id: str,
    provider: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[IntegrationUpdate]:
    result = await session.scalars(
        _updates_query(user_id, provider)
        .order_by(IntegrationUpdate.received_at.desc(), IntegrationUpdate.id)
        .limit(limit)
        .offset(offset)
    )
    return list(result.all())


async def count_updates(session: AsyncSession, user_id: str, provider: str | None = None) -> int:
    subquery = _updates_query(user_id, provider).subquery()
    return int(await session.scalar(select(func.count()).select_from(subquery)) or 0)


async def sync_connection(session: AsyncSession, user_id: str, connection_id: str) -> int:
    """Pulls recent activity for services that can't push (Confluence)."""
    connection = await get_connection(session, user_id, connection_id)
    provider = get_provider(connection.provider)
    if not provider.supports_sync:
        raise NotImplementedError(
            f"{provider.display_name} pushes its updates; there's nothing to pull"
        )
    started = _now()
    access_token = await fresh_access_token(session, connection)
    updates = await provider.fetch_updates(
        access_token, account_of(connection), _aware(connection.last_synced_at)
    )
    added = await record_updates(session, connection, updates)
    connection.last_synced_at = started
    await session.commit()
    return added


async def record_slack_event(session: AsyncSession, body: dict) -> int:
    """Files one Slack Events API callback into the inbox of every
    connected user it's addressed to. Events for users who never
    connected are dropped."""
    from app.integrations.slack import updates_from_event

    targets, update = updates_from_event(body)
    if update is None:
        return 0
    added = 0
    for team_id, slack_user_id in targets:
        candidates = (
            await session.scalars(
                select(UserConnection).where(
                    UserConnection.provider == "slack",
                    UserConnection.account_id == slack_user_id,
                )
            )
        ).all()
        for connection in candidates:
            if (connection.config or {}).get("team_id") == team_id:
                added += await record_updates(session, connection, [update])
    return added
