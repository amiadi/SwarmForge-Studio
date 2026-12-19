"""`/v1/signup`: people create their own account, alone or with a new
organization (app/api/signup.py). Public: no sign-in. Every sign-up sends
a mail, so the protections in app/api/signup_guard.py run first: a solved
puzzle from `/v1/signup/challenge`, limits per address, email, domain and
server, no throwaway-mail domains, and an outside check when one is on."""

import hashlib
from typing import Literal, cast

from fastapi import APIRouter, HTTPException, Request

from app.api import signup
from app.api import signup_guard as guard
from app.api.config import get_settings
from app.api.db import get_session_factory
from app.api.ratelimit import _enforce
from app.api.schemas import (
    SignupAccepted,
    SignupCaptchaRead,
    SignupChallengeRead,
    SignupCreate,
    SignupInfoRead,
)
from app.observability.metrics import SIGNUPS
from app.security.audit import (
    ACTOR_SYSTEM,
    ACTOR_USER,
    OUTCOME_FAILURE,
    PLATFORM_ORG,
    record_event,
    request_origin,
)

router = APIRouter(prefix="/v1/signup", tags=["signup"])

# Sign-ups the whole server takes per minute, whoever sends them.
TOTAL_PER_MINUTE = 30
# Puzzles one caller address may fetch per minute.
CHALLENGES_PER_MINUTE = 20


@router.get("", response_model=SignupInfoRead)
async def signup_info() -> SignupInfoRead:
    offered = signup.info(get_settings())
    return SignupInfoRead(
        open=offered.open,
        kinds=[cast(Literal["individual", "org"], k) for k in offered.kinds],
        terms_url=offered.terms_url,
        privacy_url=offered.privacy_url,
        terms_version=offered.terms_version,
        captcha=_captcha() if offered.open else None,
    )


def _captcha() -> SignupCaptchaRead | None:
    offered = guard.captcha_offered(get_settings())
    if offered is None:
        return None
    provider, site_key = offered
    return SignupCaptchaRead(
        provider=cast(Literal["turnstile", "recaptcha"], provider), site_key=site_key
    )


@router.get("/challenge", response_model=SignupChallengeRead)
async def signup_challenge(request: Request) -> SignupChallengeRead:
    """A new puzzle for the sign-up page to solve before it sends the
    form. 404 when sign-up is closed."""
    settings = get_settings()
    if not signup.info(settings).open:
        raise HTTPException(status_code=404, detail="sign-up isn't open here")
    ip, _ = request_origin(request)
    caller = hashlib.sha256((ip or "unknown").encode()).hexdigest()[:16]
    _enforce(f"signup-challenge:{caller}", CHALLENGES_PER_MINUTE)
    try:
        made = guard.make_challenge(settings)
    except guard.SignupRefused as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return SignupChallengeRead(
        algorithm="SHA-256",
        challenge=made.challenge,
        salt=made.salt,
        signature=made.signature,
        maxnumber=made.maxnumber,
    )


def _refused_status(reason: str) -> int:
    if reason.startswith("limit_"):
        return 429
    if reason in ("no_key", "captcha_unset", "captcha_unreachable"):
        return 503
    return 400


@router.post("", response_model=SignupAccepted, status_code=202)
async def sign_up(body: SignupCreate, request: Request) -> SignupAccepted:
    """Creates the account and has Zitadel email the invitation. The
    answer is the same for an address that already has an account. 404
    when sign-up (or this kind) is closed, 409 for an organization name
    that's taken, 400 when the terms changed since the page was opened or
    a protection refused it (puzzle, outside check, email domain), 429
    when a limit is reached, 502 when Zitadel failed (nothing is kept)."""
    settings = get_settings()
    ip, user_agent = request_origin(request)
    caller = hashlib.sha256((ip or "unknown").encode()).hexdigest()[:16]
    _enforce(f"signup:{caller}", settings.signup_rate_limit_per_minute)
    _enforce("signup:all", TOTAL_PER_MINUTE)
    if body.kind not in signup.info(settings).kinds:
        raise HTTPException(status_code=404, detail="sign-up isn't open here")
    factory = get_session_factory()
    domain = guard.email_domain(body.email)
    email_hash: str | None = None
    ip_hash: str | None = None

    async def note(
        outcome: str,
        reason: str | None = None,
        user_id: str | None = None,
        org_id: str | None = None,
    ) -> None:
        if email_hash is None:
            SIGNUPS.add(1, {"kind": body.kind, "outcome": outcome, "reason": reason or ""})
            return
        await guard.record_attempt(
            factory,
            kind=body.kind,
            email_hash=email_hash,
            domain=domain,
            ip_hash=ip_hash,
            outcome=outcome,
            reason=reason,
            user_id=user_id,
            org_id=org_id,
        )

    try:
        email_hash = guard.keyed_hash(body.email)
        ip_hash = guard.keyed_hash(ip) if ip else None
        challenge = guard.check_solution(body.proof.model_dump() if body.proof else None)
        await guard.spend_challenge(factory, challenge, settings)
        await guard.check_captcha(settings, body.captcha_token, ip)
        guard.check_domain(settings, body.email)
        async with factory() as session:
            await guard.check_limits(session, settings, email_hash, domain, ip_hash)
    except guard.SignupRefused as exc:
        await note(guard.REFUSED, exc.reason)
        raise HTTPException(status_code=_refused_status(exc.reason), detail=str(exc)) from exc
    try:
        result = await signup.sign_up(
            settings,
            kind=body.kind,
            email=body.email,
            given_name=body.given_name,
            family_name=body.family_name,
            org_name=body.org_name,
            terms_version=body.terms_version,
        )
    except signup.SignupClosed as exc:
        raise HTTPException(status_code=404, detail="sign-up isn't open here") from exc
    except signup.SignupOutdated as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except signup.SignupConflict as exc:
        await note(guard.FAILED, "org_name_taken")
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except signup.SignupFailed as exc:
        await note(guard.FAILED, "zitadel")
        await record_event(
            org_id=PLATFORM_ORG,
            action=f"signup.{body.kind}",
            outcome=OUTCOME_FAILURE,
            actor_type=ACTOR_SYSTEM,
            ip_address=ip,
            user_agent=user_agent,
            details={"error": str(exc)},
        )
        raise HTTPException(
            status_code=502, detail="the account couldn't be created; try again later"
        ) from exc
    if not result.created:
        await note(guard.EXISTING)
    else:
        await note(guard.CREATED, user_id=result.user_id, org_id=result.org_id)
        space = result.org_id or f"personal:{result.user_id}"
        await record_event(
            org_id=space,
            action=f"signup.{body.kind}",
            actor_type=ACTOR_USER,
            actor_id=result.user_id,
            resource_type="org" if result.org_id else "user",
            resource_id=result.org_id or result.user_id,
            ip_address=ip,
            user_agent=user_agent,
            details={
                "terms_version": body.terms_version,
                "accepted_terms": True,
                "accepted_privacy": True,
            },
        )
    return SignupAccepted()
