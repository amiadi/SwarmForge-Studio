"""Personal API keys: long-lived bearer tokens for scripts and tools.

A user makes a key on their Account page (`POST /v1/api-keys`) and
sends it as `Authorization: Bearer sfk_...`. The key acts as that user,
in the one scope (org, or their personal space) it was made in, with
one role: at most the role they held there when they made it.

Format: `sfk_<prefix>_<secret>`, where `prefix` is 8 hex characters
(the key's public id, shown in the interface and the audit log) and
`secret` is 43 random URL-safe characters. Only the SHA-256 of the
whole key is stored; a request looks the key up by its prefix and
compares hashes in constant time.

A key can never:
- manage API keys (create, revoke, or list anyone else's),
- change members, roles or the org's admin (`/v1/members` writes),
- change the account's password, two-step sign-in or sessions,
- act as a system admin (`system_admin` is never granted to a key).

A key expires (90 days by default, at most 365) and can be revoked at
any time by its owner or an admin of its org. When a member's role is
lowered through SwarmForge's own member routes, their keys above the
new role are revoked; removing a member revokes all of their keys in
that org. Changes made directly in Zitadel are caught too: before a key
acts, its owner is checked there (app/api/api_key_owners.py), and a key
whose owner was deactivated, removed or lowered below the key's role is
revoked. Keys nobody uses are checked by `sweep_idle_keys`.
"""

import asyncio
import hashlib
import hmac
import logging
import secrets as pysecrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api import api_key_owners
from app.api.auth import PERSONAL_ORG_PREFIX, ROLE_RANK, AuthContext
from app.api.models import ApiKey
from app.api.schemas import ApiKeyRead

logger = logging.getLogger(__name__)

KEY_PREFIX = "sfk_"
PREFIX_LENGTH = 8
MAX_ACTIVE_PER_USER = 20
DEFAULT_EXPIRY_DAYS = 90
MAX_EXPIRY_DAYS = 365
# `last_used_at` is written at most this often per key, so a busy script
# doesn't turn every request into a write.
LAST_USED_EVERY = timedelta(minutes=1)


class TooManyKeysError(Exception):
    pass


class RoleTooHighError(Exception):
    pass


class ApiKeyNotFoundError(Exception):
    pass


def now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(moment: datetime) -> datetime:
    # SQLite hands back naive datetimes; Postgres aware ones.
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def generate_key() -> tuple[str, str]:
    """A new key and its public prefix."""
    prefix = pysecrets.token_hex(PREFIX_LENGTH // 2)
    return f"{KEY_PREFIX}{prefix}_{pysecrets.token_urlsafe(32)}", prefix


def parse_prefix(key: str) -> str | None:
    """The prefix of a well-formed key, else None."""
    if not key.startswith(KEY_PREFIX):
        return None
    rest = key[len(KEY_PREFIX) :]
    prefix, sep, secret = rest.partition("_")
    if sep != "_" or len(prefix) != PREFIX_LENGTH or len(secret) < 32:
        return None
    if any(c not in "0123456789abcdef" for c in prefix):
        return None
    return prefix


def is_active(key: ApiKey, at: datetime | None = None) -> bool:
    return key.revoked_at is None and _aware(key.expires_at) > (at or now())


def highest_role(user: AuthContext) -> str | None:
    """The role a key made by `user` may have at most. In their personal
    space a user is its only member and manages everything in it."""
    if user.org_id.startswith(PERSONAL_ORG_PREFIX) and user.api_key_id is None:
        return "admin"
    ranked = [r for r in user.roles if r in ROLE_RANK]
    return max(ranked, key=ROLE_RANK.__getitem__) if ranked else None


def to_read(key: ApiKey) -> ApiKeyRead:
    return ApiKeyRead(
        id=key.id,
        org_id=key.org_id,
        user_id=key.user_id,
        name=key.name,
        prefix=key.prefix,
        role=key.role,
        expires_at=_aware(key.expires_at),
        last_used_at=_aware(key.last_used_at) if key.last_used_at else None,
        revoked_at=_aware(key.revoked_at) if key.revoked_at else None,
        created_at=_aware(key.created_at),
        active=is_active(key),
    )


async def create(
    session: AsyncSession,
    user: AuthContext,
    name: str,
    role: str,
    expires_in_days: int = DEFAULT_EXPIRY_DAYS,
) -> tuple[ApiKey, str]:
    """Saves a new key for `user` in their current scope; returns the row
    and the whole key, which is never seen again."""
    cap = highest_role(user)
    if cap is None or ROLE_RANK[role] > ROLE_RANK[cap]:
        raise RoleTooHighError(
            f"a key can have at most your own role here ({cap or 'none'}), not {role!r}"
        )
    if not 1 <= expires_in_days <= MAX_EXPIRY_DAYS:
        raise ValueError(f"expires_in_days must be 1-{MAX_EXPIRY_DAYS}")
    moment = now()
    active = await session.scalar(
        select(func.count())
        .select_from(ApiKey)
        .where(
            ApiKey.user_id == user.user_id,
            ApiKey.revoked_at.is_(None),
            ApiKey.expires_at > moment,
        )
    )
    if (active or 0) >= MAX_ACTIVE_PER_USER:
        raise TooManyKeysError(
            f"you already have {MAX_ACTIVE_PER_USER} active API keys; revoke one first"
        )
    while True:
        key, prefix = generate_key()
        taken = await session.scalar(select(ApiKey.id).where(ApiKey.prefix == prefix))
        if taken is None:
            break
    row = ApiKey(
        org_id=user.org_id,
        user_id=user.user_id,
        name=name,
        prefix=prefix,
        key_hash=hash_key(key),
        role=role,
        expires_at=moment + timedelta(days=expires_in_days),
        created_at=moment,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row, key


async def authenticate(session: AsyncSession, key: str) -> ApiKey | None:
    """The active key `key` names, else None (unknown, wrong secret,
    revoked or expired all look the same to the caller). Notes the use,
    at most once a minute."""
    prefix = parse_prefix(key)
    if prefix is None:
        return None
    row = await session.scalar(select(ApiKey).where(ApiKey.prefix == prefix))
    if row is None or not hmac.compare_digest(row.key_hash, hash_key(key)):
        return None
    moment = now()
    if not is_active(row, moment):
        return None
    if row.last_used_at is None or moment - _aware(row.last_used_at) >= LAST_USED_EVERY:
        row.last_used_at = moment
        await session.commit()
    return row


async def list_keys(session: AsyncSession, org_id: str, user_id: str | None = None) -> list[ApiKey]:
    """Keys in `org_id`: one user's, or (user_id None) everyone's."""
    query = select(ApiKey).where(ApiKey.org_id == org_id)
    if user_id is not None:
        query = query.where(ApiKey.user_id == user_id)
    return list((await session.scalars(query.order_by(ApiKey.created_at.desc()))).all())


async def get_in_scope(session: AsyncSession, org_id: str, key_id: str) -> ApiKey:
    row = await session.get(ApiKey, key_id)
    if row is None or row.org_id != org_id:
        raise ApiKeyNotFoundError(key_id)
    return row


async def revoke(session: AsyncSession, row: ApiKey) -> ApiKey:
    if row.revoked_at is None:
        row.revoked_at = now()
        await session.commit()
        await session.refresh(row)
    return row


async def revoke_above(
    session: AsyncSession, org_id: str, user_id: str, new_role: str | None
) -> list[ApiKey]:
    """After a member's role change (`new_role`) or removal (None):
    revokes their active keys in `org_id` whose role is above it."""
    moment = now()
    rows = (
        await session.scalars(
            select(ApiKey).where(
                ApiKey.org_id == org_id,
                ApiKey.user_id == user_id,
                ApiKey.revoked_at.is_(None),
            )
        )
    ).all()
    limit = -1 if new_role is None else ROLE_RANK.get(new_role, -1)
    revoked = []
    for row in rows:
        if is_active(row, moment) and ROLE_RANK.get(row.role, 99) > limit:
            row.revoked_at = moment
            revoked.append(row)
    if revoked:
        await session.commit()
    return revoked


async def _audit_owner_revoke(row: ApiKey, reason: str | None) -> None:
    from app.security.audit import ACTOR_SYSTEM, record_event

    await record_event(
        org_id=row.org_id,
        action="api_key.revoke",
        actor_type=ACTOR_SYSTEM,
        actor_id="zitadel-check",
        resource_type="api_key",
        resource_id=row.id,
        details={
            "name": row.name,
            "prefix": row.prefix,
            "owner": row.user_id,
            "role": row.role,
            "reason": reason,
        },
    )


async def owner_allows(session: AsyncSession, row: ApiKey) -> bool:
    """Whether `row`'s owner may still do what the key does, per Zitadel
    (app/api/api_key_owners.py). Revokes the key (and audits it) when
    they may not. Raises `api_key_owners.OwnerCheckUnavailable`."""
    found = await api_key_owners.check(row.org_id, row.user_id, row.role)
    if found.revoke:
        await revoke(session, row)
        await _audit_owner_revoke(row, found.reason)
    return found.allowed


async def sweep_idle_keys(
    session_factory: async_sessionmaker[AsyncSession], idle: timedelta
) -> list[ApiKey]:
    """Checks every active key unused for `idle` (or never used and made
    that long ago) against Zitadel, and revokes those whose owner was
    deactivated, removed or lowered below the key's role. Being idle
    alone never revokes a key. Returns the keys revoked."""
    if not api_key_owners.checks_owners():
        return []
    moment = now()
    cutoff = moment - idle
    async with session_factory() as session:
        rows = (
            await session.scalars(
                select(ApiKey).where(
                    ApiKey.revoked_at.is_(None),
                    ApiKey.expires_at > moment,
                    func.coalesce(ApiKey.last_used_at, ApiKey.created_at) < cutoff,
                )
            )
        ).all()
        revoked = []
        for row in rows:
            try:
                found = await api_key_owners.check(row.org_id, row.user_id, row.role, fresh=True)
            except api_key_owners.OwnerCheckUnavailable as exc:
                logger.warning("API key sweep: can't check key %s now: %s", row.prefix, exc)
                continue
            if found.revoke:
                await revoke(session, row)
                await _audit_owner_revoke(row, found.reason)
                revoked.append(row)
    return revoked


async def sweep_loop(
    session_factory: async_sessionmaker[AsyncSession], every: timedelta, idle: timedelta
) -> None:
    """Runs `sweep_idle_keys` every `every`, for the API's lifetime."""
    while True:
        await asyncio.sleep(every.total_seconds())
        try:
            revoked = await sweep_idle_keys(session_factory, idle)
            if revoked:
                logger.info("API key sweep revoked %d key(s)", len(revoked))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("API key sweep failed; trying again next time")
