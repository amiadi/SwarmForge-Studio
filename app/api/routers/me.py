"""`GET /v1/me/orgs`: the spaces the caller can act in, for the web
interface's org switcher.

A space is the org the user belongs to, any other org they hold an org
role in (the token's roles claim lists, for each role, the orgs it was
granted in), and their personal space. A request acts in one of them by
sending its id in the `X-SwarmForge-Org` header (`personal` for the
personal space; app/api/auth.py); the id comes from here, so the
interface never has to guess one.

This answers from the token alone. Roles granted or taken away after
the user signed in show up after their next sign-in, as everywhere
else in this API.
"""

import jwt
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from app.api.auth import org_choices, verify_token_claims
from app.api.ratelimit import limit_api_requests

router = APIRouter(prefix="/v1/me", tags=["me"], dependencies=[Depends(limit_api_requests)])

_bearer = HTTPBearer(auto_error=False)


class OrgChoiceRead(BaseModel):
    id: str
    name: str
    roles: list[str]
    personal: bool = False
    # The org the user belongs to (or, for a user of no org, the
    # personal space): where a request without the header acts.
    home: bool = False


@router.get("/orgs", response_model=list[OrgChoiceRead])
async def my_orgs(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> list[OrgChoiceRead]:
    if credentials is None:
        raise HTTPException(status_code=401, detail="missing bearer token")
    try:
        claims = verify_token_claims(credentials.credentials)
    except jwt.InvalidTokenError as exc:
        raise HTTPException(status_code=401, detail=f"invalid token: {exc}") from exc
    return [
        OrgChoiceRead(
            id=choice.id,
            name=choice.name,
            roles=list(choice.roles),
            personal=choice.personal,
            home=choice.home,
        )
        for choice in org_choices(claims)
    ]
