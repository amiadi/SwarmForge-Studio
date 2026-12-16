"""Saved model credentials: an org's (or personal user's) LLM keys and
self-hosted model servers, kept once, encrypted, so a run doesn't have to
send a key every time.

Every function takes the caller's scope (`org_id`, which for a user
without an org is `personal:<user id>`) and filters by it; a credential
of another scope answers exactly like one that doesn't exist.

The secret is encrypted with the same key ring as every other stored
credential (app/api/secrets.py) and never leaves this module in the
clear except through `decrypt_api_key`, which the worker calls inside
the activity (app/durable/stored_credentials.py). A run carries only the
credential's id — see `app.api.service.start_run`.
"""

import json
from datetime import datetime, timezone

import httpx
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.models import ModelCredential, ModelCredentialKind
from app.api.schemas import (
    ModelCredentialCheck,
    ModelCredentialCreate,
    ModelCredentialRead,
    ModelCredentialUpdate,
)
from app.api.secrets import decrypt_secret, encrypt_secret
from app.providers import local_models

# How long POST /v1/model-credentials/{id}/check waits for a server.
CHECK_TIMEOUT_SECONDS = 5.0


class ModelCredentialNotFoundError(LookupError, ValueError):
    """Also a ValueError, so a webhook-triggered run naming a missing
    credential is reported like any other bad request."""


class DuplicateNameError(ValueError):
    pass


class NoDefaultCredentialError(ValueError):
    """A run named no credential and its scope has no default saved."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hint(api_key: str) -> str:
    # Short keys would give most of themselves away; show nothing then.
    return f"…{api_key[-4:]}" if len(api_key) >= 12 else "…"


def _encrypt_key(api_key: str) -> str:
    return encrypt_secret(json.dumps({"api_key": api_key}))


def decrypt_api_key(credential: ModelCredential) -> str | None:
    if not credential.encrypted_secret:
        return None
    return json.loads(decrypt_secret(credential.encrypted_secret)).get("api_key")


def to_read(credential: ModelCredential) -> ModelCredentialRead:
    return ModelCredentialRead(
        id=credential.id,
        org_id=credential.org_id,
        name=credential.name,
        kind=credential.kind,
        provider=credential.provider,
        api_base=credential.api_base,
        has_api_key=credential.encrypted_secret is not None,
        secret_hint=credential.secret_hint,
        is_default=credential.is_default,
        created_by=credential.created_by,
        last_used_at=credential.last_used_at,
        created_at=credential.created_at,
        updated_at=credential.updated_at,
    )


async def _name_taken(
    session: AsyncSession, org_id: str, name: str, except_id: str | None = None
) -> bool:
    query = (
        select(func.count())
        .select_from(ModelCredential)
        .where(ModelCredential.org_id == org_id, ModelCredential.name == name)
    )
    if except_id:
        query = query.where(ModelCredential.id != except_id)
    return bool(await session.scalar(query))


async def _clear_default(session: AsyncSession, org_id: str, except_id: str | None) -> None:
    query = update(ModelCredential).where(
        ModelCredential.org_id == org_id, ModelCredential.is_default.is_(True)
    )
    if except_id:
        query = query.where(ModelCredential.id != except_id)
    await session.execute(
        query.values(is_default=False).execution_options(synchronize_session=False)
    )


async def create(
    session: AsyncSession, org_id: str, data: ModelCredentialCreate, created_by: str | None
) -> ModelCredential:
    if await _name_taken(session, org_id, data.name):
        raise DuplicateNameError(f"a model credential named {data.name!r} already exists")
    has_any = bool(
        await session.scalar(
            select(func.count())
            .select_from(ModelCredential)
            .where(ModelCredential.org_id == org_id)
        )
    )
    # The first credential a scope saves becomes its default, so "save a
    # key, then just run" works without a second step.
    is_default = data.is_default or not has_any
    now = _now()
    credential = ModelCredential(
        org_id=org_id,
        name=data.name,
        kind=data.kind,
        provider=data.provider,
        api_base=data.api_base,
        encrypted_secret=_encrypt_key(data.api_key) if data.api_key else None,
        secret_hint=_hint(data.api_key) if data.api_key else None,
        is_default=is_default,
        created_by=created_by,
        created_at=now,
        updated_at=now,
    )
    if is_default:
        await _clear_default(session, org_id, except_id=None)
    session.add(credential)
    await session.commit()
    await session.refresh(credential)
    return credential


async def list_for_scope(session: AsyncSession, org_id: str) -> list[ModelCredential]:
    result = await session.scalars(
        select(ModelCredential)
        .where(ModelCredential.org_id == org_id)
        .order_by(ModelCredential.created_at, ModelCredential.id)
    )
    return list(result.all())


async def get(session: AsyncSession, org_id: str, credential_id: str) -> ModelCredential:
    credential = await session.get(ModelCredential, credential_id)
    if credential is None or credential.org_id != org_id:
        raise ModelCredentialNotFoundError(f"no model credential with id {credential_id!r}")
    return credential


async def get_default(session: AsyncSession, org_id: str) -> ModelCredential:
    credential = await session.scalar(
        select(ModelCredential).where(
            ModelCredential.org_id == org_id, ModelCredential.is_default.is_(True)
        )
    )
    if credential is None:
        raise NoDefaultCredentialError(
            "no credential was given and this org has no default saved model credential; "
            "save one with POST /v1/model-credentials or pass a credential"
        )
    return credential


async def update_credential(
    session: AsyncSession, org_id: str, credential_id: str, data: ModelCredentialUpdate
) -> tuple[ModelCredential, list[str]]:
    """Returns the updated credential and which fields changed (names
    only — for the audit log)."""
    credential = await get(session, org_id, credential_id)
    changed: list[str] = []
    if data.name is not None and data.name != credential.name:
        if await _name_taken(session, org_id, data.name, except_id=credential.id):
            raise DuplicateNameError(f"a model credential named {data.name!r} already exists")
        credential.name = data.name
        changed.append("name")
    if "provider" in data.model_fields_set and data.provider != credential.provider:
        credential.provider = data.provider
        changed.append("provider")
    if data.api_base is not None and data.api_base != credential.api_base:
        credential.api_base = data.api_base
        changed.append("api_base")
    if data.api_key:
        credential.encrypted_secret = _encrypt_key(data.api_key)
        credential.secret_hint = _hint(data.api_key)
        changed.append("api_key")
    elif data.clear_api_key and credential.encrypted_secret is not None:
        if credential.kind == ModelCredentialKind.api_key:
            raise ValueError("a kind='api_key' credential can't be left without a key")
        credential.encrypted_secret = None
        credential.secret_hint = None
        changed.append("api_key")
    if data.is_default is not None and data.is_default != credential.is_default:
        if data.is_default:
            await _clear_default(session, org_id, except_id=credential.id)
        credential.is_default = data.is_default
        changed.append("is_default")
    if changed:
        credential.updated_at = _now()
    await session.commit()
    await session.refresh(credential)
    return credential, changed


async def delete(session: AsyncSession, org_id: str, credential_id: str) -> ModelCredential:
    credential = await get(session, org_id, credential_id)
    await session.delete(credential)
    await session.commit()
    return credential


async def check(credential: ModelCredential) -> ModelCredentialCheck:
    """For a `local` credential: asks the server for its model list, with
    the saved key if there is one. A quick way to see that the address and
    key are right before a run needs them, and where the swarm editor gets
    the names it offers. Only the model ids come back, never the key.

    It asks the OpenAI-compatible `GET /v1/models` first, which vLLM,
    Ollama, LM Studio and llama.cpp all serve (`/v1` is added to an
    address saved without it). If that path isn't there (404), it asks
    Ollama's own `GET /api/tags`.
    """
    if credential.kind != ModelCredentialKind.local or not credential.api_base:
        raise ValueError("only kind='local' credentials (a self-hosted server) can be checked")
    api_key = decrypt_api_key(credential)
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        async with httpx.AsyncClient(
            timeout=CHECK_TIMEOUT_SECONDS, follow_redirects=False
        ) as client:
            response = await client.get(
                f"{local_models.openai_base(credential.api_base)}/models", headers=headers
            )
            native = False
            if response.status_code == 404:
                fallback = await client.get(
                    f"{local_models.native_base(credential.api_base)}/api/tags", headers=headers
                )
                if fallback.status_code == 200:
                    response, native = fallback, True
    except httpx.HTTPError as exc:
        return ModelCredentialCheck(
            ok=False, error=f"could not reach the server: {type(exc).__name__}"
        )
    if response.status_code != 200:
        return ModelCredentialCheck(
            ok=False, error=f"the server answered HTTP {response.status_code}"
        )
    try:
        body = response.json()
        if native:
            items, key = body.get("models", []), "name"
        else:
            items, key = body.get("data", []), "id"
        models = [str(item[key]) for item in items if isinstance(item, dict) and key in item]
    except (ValueError, AttributeError):
        return ModelCredentialCheck(ok=False, error="the server's answer wasn't a model list")
    return ModelCredentialCheck(ok=True, models=models[:200])
