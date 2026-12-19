"""Keeps bots from using sign-up (app/api/signup.py).

Sign-up has no password and sends a mail, so a bot that can post the form
can flood Zitadel with accounts and someone's mailbox with invitations.
Several layers, each cheap, all on the server, none sending the person
anywhere else unless the system admin chooses to:

1. **Proof of work** (`GET /v1/signup/challenge`): the server hands out a
   challenge signed with a key derived from the secrets key ring; the
   browser searches for the number whose SHA-256 matches (the ALTCHA
   scheme: SHA-256(salt + number) == challenge, HMAC-SHA-256 signature,
   an expiry in the salt). About a second for one person, real cost for
   thousands. Each solution is spent once (`used_signup_challenges`).
2. **Limits**, counted in the database so they hold across API replicas:
   per caller address and per server per hour, per email address per day,
   per email domain per hour. Plus the per-minute limit in the router.
3. **Domains**: throwaway-mail domains are refused (a CC0 list,
   app/api/data/disposable_domains.txt, plus SWARMFORGE_SIGNUP_BLOCKED_
   DOMAINS); with SWARMFORGE_SIGNUP_ALLOWED_DOMAINS only those may sign up.
4. **Cleanup**: a sign-up whose invitation nobody opened within a day is
   removed, with the org it made (`sweep_unverified`). Until they open
   it the account has no password, so it can't sign in or run anything.
5. **Optional outside check**: Cloudflare Turnstile or Google reCAPTCHA,
   verified on the server, when the system admin turns one on.
6. **An alert** in Grafana when sign-ups come in bursts
   (`swarmforge_signups_total`).

No email address is stored: an HMAC of it, and its domain.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets as pysecrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs

import httpx
from sqlalchemy import ColumnElement, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.config import Settings
from app.api.models import SignupAttempt, UsedSignupChallenge
from app.observability.metrics import SIGNUPS

logger = logging.getLogger(__name__)

ALGORITHM = "SHA-256"
DISPOSABLE_FILE = Path(__file__).parent / "data" / "disposable_domains.txt"
CAPTCHA_URLS = {
    "turnstile": "https://challenges.cloudflare.com/turnstile/v0/siteverify",
    "recaptcha": "https://www.google.com/recaptcha/api/siteverify",
}

CREATED = "created"
EXISTING = "existing"
REFUSED = "refused"
FAILED = "failed"


class SignupRefused(Exception):
    """A protection said no. `reason` is a short code for the log and the
    metric; the message is what the person may be told."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


# --- keys and hashes ------------------------------------------------------------


def _key() -> bytes:
    from app.api.secrets import configured_keys

    keys = configured_keys()
    if not keys:
        raise SignupRefused("no_key", "sign-up isn't set up on this server")
    return hashlib.sha256(b"swarmforge-signup\0" + keys[0].encode()).digest()


def keyed_hash(value: str) -> str:
    """The same value always gives the same hash; without the key it says
    nothing about the value."""
    return hmac.new(_key(), value.strip().lower().encode(), hashlib.sha256).hexdigest()


def email_domain(email: str) -> str:
    return email.strip().rsplit("@", 1)[-1].lower().rstrip(".")


# --- proof of work ----------------------------------------------------------------


@dataclass(frozen=True)
class Challenge:
    algorithm: str
    challenge: str
    salt: str
    signature: str
    maxnumber: int


def make_challenge(settings: Settings, now: float | None = None) -> Challenge:
    """A new challenge: the number is picked at random, and only its hash
    goes out."""
    maxnumber = max(1, settings.signup_pow_max_number)
    expires = int((now or time.time()) + settings.signup_pow_minutes * 60)
    salt = f"{pysecrets.token_hex(12)}?expires={expires}"
    number = pysecrets.randbelow(maxnumber + 1)
    challenge = hashlib.sha256(f"{salt}{number}".encode()).hexdigest()
    signature = hmac.new(_key(), challenge.encode(), hashlib.sha256).hexdigest()
    return Challenge(ALGORITHM, challenge, salt, signature, maxnumber)


def check_solution(solution: dict | None, now: float | None = None) -> str:
    """The challenge (its hash) when `solution` is a valid, unexpired
    answer to a challenge this server made; raises SignupRefused if not.
    Whether it was already spent is checked by `spend_challenge`."""
    if not isinstance(solution, dict):
        raise SignupRefused("pow_missing", "the check in the page didn't run; reload it")
    try:
        algorithm = str(solution["algorithm"])
        challenge = str(solution["challenge"])
        salt = str(solution["salt"])
        signature = str(solution["signature"])
        number = int(solution["number"])
    except (KeyError, TypeError, ValueError) as exc:
        raise SignupRefused("pow_malformed", "the check in the page didn't run; reload it") from exc
    expected = hmac.new(_key(), challenge.encode(), hashlib.sha256).hexdigest()
    if algorithm != ALGORITHM or not hmac.compare_digest(expected, signature):
        raise SignupRefused("pow_forged", "the check in the page failed; reload it")
    expires = parse_qs(salt.partition("?")[2]).get("expires", ["0"])[0]
    if not expires.isdigit() or int(expires) < (now or time.time()):
        raise SignupRefused("pow_expired", "the page was open too long; reload it")
    answer = hashlib.sha256(f"{salt}{number}".encode()).hexdigest()
    if not hmac.compare_digest(answer, challenge):
        raise SignupRefused("pow_wrong", "the check in the page failed; reload it")
    return challenge


async def spend_challenge(
    factory: async_sessionmaker[AsyncSession], challenge: str, settings: Settings
) -> None:
    """Marks a solved challenge used; a second use is refused."""
    expires = datetime.now(timezone.utc) + timedelta(minutes=settings.signup_pow_minutes)
    async with factory() as session:
        session.add(UsedSignupChallenge(challenge=challenge, expires_at=expires))
        try:
            await session.commit()
        except IntegrityError as exc:
            raise SignupRefused(
                "pow_reused", "the check in the page was already used; reload it"
            ) from exc


def solve(challenge: Challenge) -> int:
    """What the browser does (tests, and scripts that sign up)."""
    for number in range(challenge.maxnumber + 1):
        if hashlib.sha256(f"{challenge.salt}{number}".encode()).hexdigest() == challenge.challenge:
            return number
    raise ValueError("no solution")


# --- domains ----------------------------------------------------------------------


@lru_cache(maxsize=1)
def _disposable() -> frozenset[str]:
    try:
        text = DISPOSABLE_FILE.read_text(encoding="utf-8")
    except OSError:
        logger.error("sign-up: the throwaway-domain list %s can't be read", DISPOSABLE_FILE)
        return frozenset()
    return frozenset(
        line.strip().lower()
        for line in text.splitlines()
        if line.strip() and not line.startswith("#")
    )


def _listed(domain: str, listed: frozenset[str] | set[str]) -> bool:
    """`domain` or any domain it's under is in `listed`."""
    parts = domain.split(".")
    return any(".".join(parts[i:]) in listed for i in range(len(parts) - 1))


def _domains(value: str) -> set[str]:
    return {d.strip().lower().lstrip("@").rstrip(".") for d in value.split(",") if d.strip()}


def check_domain(settings: Settings, email: str) -> None:
    domain = email_domain(email)
    allowed = _domains(settings.signup_allowed_domains)
    if allowed and not _listed(domain, allowed):
        raise SignupRefused(
            "domain_not_allowed", "sign-up here is only for addresses of certain organizations"
        )
    if _listed(domain, _disposable()) or _listed(domain, _domains(settings.signup_blocked_domains)):
        raise SignupRefused("domain_blocked", "sign up with a permanent email address")


# --- limits -----------------------------------------------------------------------


async def check_limits(
    session: AsyncSession, settings: Settings, email_hash: str, domain: str, ip_hash: str | None
) -> None:
    """Counts what came in (refused attempts don't count) and refuses when
    a limit is reached."""
    now = datetime.now(timezone.utc)
    hour = now - timedelta(hours=1)
    day = now - timedelta(days=1)

    async def count(*where: ColumnElement[bool], since: datetime) -> int:
        value = await session.scalar(
            select(func.count(SignupAttempt.id)).where(
                SignupAttempt.created_at >= since, SignupAttempt.outcome != REFUSED, *where
            )
        )
        return int(value or 0)

    limits: list[tuple[str, int, int]] = [
        ("limit_server", settings.signup_max_per_hour, await count(since=hour)),
        (
            "limit_email",
            settings.signup_max_per_email_per_day,
            await count(SignupAttempt.email_hash == email_hash, since=day),
        ),
        (
            "limit_domain",
            settings.signup_max_per_domain_per_hour,
            await count(SignupAttempt.domain == domain, since=hour),
        ),
    ]
    if ip_hash:
        limits.append(
            (
                "limit_address",
                settings.signup_max_per_ip_per_hour,
                await count(SignupAttempt.ip_hash == ip_hash, since=hour),
            )
        )
    for reason, limit, used in limits:
        if limit > 0 and used >= limit:
            raise SignupRefused(reason, "too many sign-ups just now; try again later")


async def record_attempt(
    factory: async_sessionmaker[AsyncSession],
    *,
    kind: str,
    email_hash: str,
    domain: str,
    ip_hash: str | None,
    outcome: str,
    reason: str | None = None,
    user_id: str | None = None,
    org_id: str | None = None,
) -> None:
    """Counts the attempt in the metric. Refused ones end there: they
    don't count toward the limits, and a bot's refusals would only fill
    the table."""
    SIGNUPS.add(1, {"kind": kind, "outcome": outcome, "reason": reason or ""})
    if outcome == REFUSED:
        return
    async with factory() as session:
        session.add(
            SignupAttempt(
                kind=kind,
                email_hash=email_hash,
                domain=domain[:255],
                ip_hash=ip_hash,
                outcome=outcome,
                user_id=user_id,
                org_id=org_id,
                created_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()


# --- an outside check (optional) --------------------------------------------------


def captcha_offered(settings: Settings) -> tuple[str, str] | None:
    """(provider, site key) when an outside check is on and set up."""
    provider = (settings.signup_captcha or "").strip().lower()
    site_key = settings.signup_captcha_site_key
    if provider in CAPTCHA_URLS and site_key and settings.signup_captcha_secret_path:
        return provider, site_key
    return None


async def check_captcha(
    settings: Settings,
    token: str | None,
    remote_ip: str | None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    offered = captcha_offered(settings)
    if offered is None:
        return
    provider, _ = offered
    if not token:
        raise SignupRefused("captcha_missing", "finish the check on the page first")
    try:
        with open(str(settings.signup_captcha_secret_path), encoding="utf-8") as f:
            secret = f.read().strip()
    except OSError as exc:
        raise SignupRefused("captcha_unset", "sign-up's outside check isn't set up") from exc
    form = {"secret": secret, "response": token}
    if remote_ip:
        form["remoteip"] = remote_ip
    try:
        async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
            response = await client.post(CAPTCHA_URLS[provider], data=form)
        ok = response.status_code == 200 and bool(response.json().get("success"))
    except (httpx.HTTPError, ValueError) as exc:
        raise SignupRefused(
            "captcha_unreachable", "the check on the page can't be verified now"
        ) from exc
    if not ok:
        raise SignupRefused("captcha_failed", "the check on the page failed; try again")


# --- removing sign-ups nobody finished --------------------------------------------

# A user's state in Zitadel ("initial" until they set a password; None
# when gone), and the removal of a sign-up's account (kind, user, org):
# False when it was kept (an org someone else has joined).
UserState = Callable[[str], Awaitable[str | None]]
Remove = Callable[[str, str | None, str | None], Awaitable[bool]]


async def sweep_unverified(
    factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    user_state: UserState,
    remove: Remove,
) -> int:
    """Removes created sign-ups older than `signup_unverified_hours` whose
    person never opened the invitation; marks the others verified.
    Returns how many were removed."""
    if settings.signup_unverified_hours <= 0:
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(hours=settings.signup_unverified_hours)
    removed = 0
    async with factory() as session:
        rows = (
            await session.scalars(
                select(SignupAttempt).where(
                    SignupAttempt.outcome == CREATED,
                    SignupAttempt.verified_at.is_(None),
                    SignupAttempt.removed_at.is_(None),
                    SignupAttempt.created_at < cutoff,
                )
            )
        ).all()
        for row in rows:
            if not row.user_id:
                continue
            try:
                state = await user_state(row.user_id)
                now = datetime.now(timezone.utc)
                if state is None:
                    row.removed_at = now  # already gone
                elif state != "initial":
                    row.verified_at = now
                elif not await remove(row.kind, row.user_id, row.org_id):
                    row.verified_at = now  # kept: someone else uses it
                else:
                    row.removed_at = now
                    removed += 1
                    SIGNUPS.add(1, {"kind": row.kind, "outcome": "removed", "reason": "unverified"})
            except Exception as exc:
                logger.warning("sign-up sweep: can't check sign-up %s now: %s", row.id, exc)
        await session.commit()
        now = datetime.now(timezone.utc)
        await session.execute(
            delete(UsedSignupChallenge).where(UsedSignupChallenge.expires_at < now)
        )
        # Attempts that made nothing only matter to the limits (a day).
        await session.execute(
            delete(SignupAttempt).where(
                SignupAttempt.outcome.in_((EXISTING, FAILED)),
                SignupAttempt.created_at < now - timedelta(days=2),
            )
        )
        await session.commit()
    return removed


async def sweep_loop(
    factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    user_state: UserState,
    remove: Remove,
) -> None:
    """Runs `sweep_unverified` every `signup_sweep_minutes`, for the API's
    lifetime."""
    every = max(1, settings.signup_sweep_minutes) * 60
    while True:
        await asyncio.sleep(every)
        try:
            removed = await sweep_unverified(
                factory, settings, user_state=user_state, remove=remove
            )
            if removed:
                logger.info("sign-up sweep removed %d unfinished sign-up(s)", removed)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("sign-up sweep failed; trying again next time")
