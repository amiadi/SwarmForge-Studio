"""Is a personal API key's owner still allowed what the key does?

A key (app/api/api_keys.py) carries the role its owner had when they
made it. Zitadel stays the source of truth for who exists and which role
they hold, and a change made there (a role lowered, a user deactivated
or deleted, a grant removed, and later changes from the org's own
directory) never passes through SwarmForge. So before a key acts, the
API asks Zitadel about its owner:

- the user still exists and isn't deactivated or deleted;
- in an org, they still hold a role there that is at least the key's.

If not, the key is revoked for good (audit `api_key.revoke`, reason
saying what changed) and the request gets the same 401 as any bad key.
A *locked* user (too many wrong passwords) is refused but the key is
kept: a lock is temporary, and anyone who knows a sign-in name could
cause one.

Answers are reused for `api_key_owner_check_seconds` (60 by default),
so a change in Zitadel stops a key within about a minute. When Zitadel
can't be reached, an answer up to `STALE_FOR` old is used; with none,
the request gets 503 rather than trusting the key blindly.

With no Zitadel service credential (`/v1/members` answers 501 then),
nothing can be checked: keys keep their stored role, as before, and the
API logs a warning at start (docs/manual/b-known-limits.md).

Keys nobody uses are checked by a sweep (`sweep_idle_keys` in
app/api/api_keys.py) once they've been idle for `api_key_idle_hours`.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import httpx

from app.api.auth import PERSONAL_ORG_PREFIX, ROLE_RANK
from app.api.config import get_settings
from app.api.zitadel_members import (
    MemberNotFound,
    MembersNotConfigured,
    ZitadelError,
    ZitadelMembers,
    is_configured,
)

logger = logging.getLogger(__name__)

# How old an answer may be when Zitadel can't be reached right now.
STALE_FOR = 600.0
_GONE_STATES = {"inactive", "deleted"}


class OwnerCheckUnavailable(RuntimeError):
    """Zitadel couldn't be asked, and no recent enough answer is kept."""


@dataclass(frozen=True)
class Owner:
    """What Zitadel says of a key's owner. `state` is "active",
    "locked" or "gone"; `role` their org role in the key's scope (None
    when they have none)."""

    state: str
    role: str | None


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    revoke: bool = False
    reason: str | None = None
    # False when Zitadel isn't set up, so nothing was checked.
    checked: bool = True


_cache: dict[tuple[str, str], tuple[float, Owner]] = {}


def clear_cache() -> None:
    _cache.clear()


def members_client(org_id: str) -> ZitadelMembers:
    """Overridden in tests."""
    settings = get_settings()
    if not is_configured(settings):
        raise MembersNotConfigured("no Zitadel service credential")
    return ZitadelMembers(settings, org_id)


def checks_owners() -> bool:
    return is_configured(get_settings())


def warn_if_unchecked() -> None:
    """Startup: says so when keys can't be checked against Zitadel."""
    if not checks_owners():
        logger.warning(
            "No Zitadel service credential (SWARMFORGE_ZITADEL_API_TOKEN_PATH): personal "
            "API keys keep the role they were made with, even after their owner's role is "
            "lowered or the owner is deactivated in Zitadel. ./install.sh sets it up."
        )


async def _ask(org_id: str, user_id: str) -> Owner:
    client = members_client(org_id)
    # Zitadel is asked about the id it gave itself (the org's member
    # list, or the personal space's own id), never a caller's string, so
    # no request path is built from what a caller sent.
    if org_id.startswith(PERSONAL_ORG_PREFIX):
        own_id = org_id.removeprefix(PERSONAL_ORG_PREFIX)
        if own_id != user_id:
            return Owner("gone", None)
        member = None
        known_id = own_id
    else:
        try:
            member = await client.get(user_id)
        except MemberNotFound:
            member = None
        if member is None:
            # No role in this org (or no such user at all).
            return Owner("active", None)
        known_id = member.user_id
    state = await client.user_state(known_id)
    if state is None or state in _GONE_STATES:
        return Owner("gone", None)
    status = "locked" if state == "locked" else "active"
    if member is None:
        # Their own space: they are its only member.
        return Owner(status, "admin")
    role = member.role if member.state == "active" and member.role in ROLE_RANK else None
    return Owner(status, role)


async def owner(org_id: str, user_id: str, *, fresh: bool = False) -> Owner | None:
    """The owner as Zitadel sees them, or None when Zitadel isn't set up.
    Raises `OwnerCheckUnavailable` when it can't be asked and nothing
    recent enough is kept."""
    if not checks_owners():
        return None
    key = (org_id, user_id)
    kept = _cache.get(key)
    moment = time.monotonic()
    ttl = get_settings().api_key_owner_check_seconds
    if kept is not None and not fresh and moment - kept[0] < ttl:
        return kept[1]
    try:
        found = await _ask(org_id, user_id)
    except (ZitadelError, httpx.HTTPError, MembersNotConfigured, OSError) as exc:
        if kept is not None and moment - kept[0] < STALE_FOR:
            logger.warning("Zitadel unreachable, using a recent answer for a key owner: %s", exc)
            return kept[1]
        raise OwnerCheckUnavailable(str(exc)) from exc
    _cache[key] = (moment, found)
    return found


def verdict(key_role: str, found: Owner | None) -> Verdict:
    """Whether a key with `key_role` may act for `found`, and whether to
    revoke it."""
    if found is None:
        return Verdict(allowed=True, checked=False)
    if found.state == "gone":
        return Verdict(False, True, "owner was deactivated or removed in Zitadel")
    if found.role is None:
        return Verdict(False, True, "owner no longer has a role in this organization")
    if ROLE_RANK[found.role] < ROLE_RANK.get(key_role, 99):
        return Verdict(False, True, f"owner's role is now {found.role}")
    if found.state == "locked":
        return Verdict(False, False, "owner's account is locked")
    return Verdict(True)


async def check(org_id: str, user_id: str, key_role: str, *, fresh: bool = False) -> Verdict:
    return verdict(key_role, await owner(org_id, user_id, fresh=fresh))
