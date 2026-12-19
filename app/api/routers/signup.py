"""`/v1/signup`: people create their own account, alone or with a new
organization (app/api/signup.py). Public: no sign-in. Limited per caller
address and in total, since every sign-up sends a mail."""

import hashlib
from typing import Literal, cast

from fastapi import APIRouter, HTTPException, Request

from app.api import signup
from app.api.config import get_settings
from app.api.ratelimit import _enforce
from app.api.schemas import SignupAccepted, SignupCreate, SignupInfoRead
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


@router.get("", response_model=SignupInfoRead)
async def signup_info() -> SignupInfoRead:
    offered = signup.info(get_settings())
    return SignupInfoRead(
        open=offered.open,
        kinds=[cast(Literal["individual", "org"], k) for k in offered.kinds],
        terms_url=offered.terms_url,
        privacy_url=offered.privacy_url,
        terms_version=offered.terms_version,
    )


@router.post("", response_model=SignupAccepted, status_code=202)
async def sign_up(body: SignupCreate, request: Request) -> SignupAccepted:
    """Creates the account and has Zitadel email the invitation. The
    answer is the same for an address that already has an account. 404
    when sign-up (or this kind) is closed, 409 for an organization name
    that's taken, 400 when the terms changed since the page was opened,
    502 when Zitadel failed (nothing is kept)."""
    settings = get_settings()
    ip, user_agent = request_origin(request)
    caller = hashlib.sha256((ip or "unknown").encode()).hexdigest()[:16]
    _enforce(f"signup:{caller}", settings.signup_rate_limit_per_minute)
    _enforce("signup:all", TOTAL_PER_MINUTE)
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
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except signup.SignupFailed as exc:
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
    if result.created:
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
