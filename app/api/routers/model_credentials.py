"""Saved model credentials: `/v1/model-credentials`.

Save an LLM key (or a self-hosted server such as vLLM) once for the
org, and runs can use it without sending a key: name it with
`{"kind": "stored", "credential_id": ...}`, or send no credential and
get the org's default. See app/api/model_credentials.py.

Reading the list is open to every member (it never contains a key);
saving, changing, deleting and checking a credential needs `admin`;
listing a self-hosted server's models (`GET .../models`, for the swarm
editor) needs `editor`. A user who belongs to no org manages their own
personal scope's.
"""

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import model_credentials
from app.api.auth import AuthContext, require_role_or_personal
from app.api.db import get_session
from app.api.model_credentials import DuplicateNameError, ModelCredentialNotFoundError
from app.api.ratelimit import limit_api_requests
from app.api.schemas import (
    ModelCredentialCheck,
    ModelCredentialCreate,
    ModelCredentialRead,
    ModelCredentialUpdate,
)
from app.api.secrets import SecretsNotConfiguredError
from app.security.audit import audit_user_action

router = APIRouter(
    prefix="/v1/model-credentials",
    tags=["model-credentials"],
    dependencies=[Depends(limit_api_requests)],
)

_NO_KEY_RING = (
    "saving model credentials needs a secrets key on the server "
    "(SWARMFORGE_SECRETS_KEYS); see docs/security/key-management.md"
)


@router.post("", response_model=ModelCredentialRead, status_code=201)
async def create_model_credential(
    data: ModelCredentialCreate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("admin")),
) -> ModelCredentialRead:
    try:
        credential = await model_credentials.create(session, user.org_id, data, user.user_id)
    except DuplicateNameError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SecretsNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=_NO_KEY_RING) from exc
    await audit_user_action(
        request,
        user,
        "model_credential.create",
        resource_type="model_credential",
        resource_id=credential.id,
        details={
            "name": credential.name,
            "kind": credential.kind.value,
            "provider": credential.provider,
            "is_default": credential.is_default,
        },
    )
    return model_credentials.to_read(credential)


@router.get("", response_model=list[ModelCredentialRead])
async def list_model_credentials(
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> list[ModelCredentialRead]:
    return [
        model_credentials.to_read(c)
        for c in await model_credentials.list_for_scope(session, user.org_id)
    ]


@router.get("/{credential_id}", response_model=ModelCredentialRead)
async def get_model_credential(
    credential_id: str,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> ModelCredentialRead:
    try:
        credential = await model_credentials.get(session, user.org_id, credential_id)
    except ModelCredentialNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return model_credentials.to_read(credential)


@router.patch("/{credential_id}", response_model=ModelCredentialRead)
async def update_model_credential(
    credential_id: str,
    data: ModelCredentialUpdate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("admin")),
) -> ModelCredentialRead:
    try:
        credential, changed = await model_credentials.update_credential(
            session, user.org_id, credential_id, data
        )
    except ModelCredentialNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DuplicateNameError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SecretsNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=_NO_KEY_RING) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if changed:
        await audit_user_action(
            request,
            user,
            "model_credential.update",
            resource_type="model_credential",
            resource_id=credential.id,
            details={"name": credential.name, "changed": changed},
        )
    return model_credentials.to_read(credential)


@router.delete("/{credential_id}", status_code=204)
async def delete_model_credential(
    credential_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("admin")),
) -> None:
    try:
        credential = await model_credentials.delete(session, user.org_id, credential_id)
    except ModelCredentialNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await audit_user_action(
        request,
        user,
        "model_credential.delete",
        resource_type="model_credential",
        resource_id=credential_id,
        details={"name": credential.name, "kind": credential.kind.value},
    )


@router.post("/{credential_id}/check", response_model=ModelCredentialCheck)
async def check_model_credential(
    credential_id: str,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("admin")),
) -> ModelCredentialCheck:
    """Asks a saved self-hosted server (`kind="local"`) for its model
    list, to confirm the address and key work."""
    try:
        credential = await model_credentials.get(session, user.org_id, credential_id)
        return await model_credentials.check(credential)
    except ModelCredentialNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SecretsNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=_NO_KEY_RING) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/{credential_id}/models", response_model=ModelCredentialCheck)
async def list_server_models(
    credential_id: str,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("editor")),
) -> ModelCredentialCheck:
    """The models a saved self-hosted server (`kind="local"`) offers, for
    whoever builds swarms to pick from. The same answer as `check`, which
    stays admin-only as part of managing the credential."""
    try:
        credential = await model_credentials.get(session, user.org_id, credential_id)
        return await model_credentials.check(credential)
    except ModelCredentialNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SecretsNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=_NO_KEY_RING) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
