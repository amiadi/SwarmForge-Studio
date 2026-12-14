"""Reads a run's saved model credential inside the activity.

A run started with a saved credential (app/api/model_credentials.py)
carries only that credential's id and its org (`credential_kind=
"stored"`). The key is read and decrypted here, on the worker, right
before the model call — so it never appears in the workflow's input or
Temporal's history, and a key that's rotated mid-run is picked up by the
next agent's turn.

The lookup is by id *and* org: a run can only use its own org's (or its
personal scope's) credentials.
"""

from temporalio.exceptions import ApplicationError

from app.providers import ApiKeyCredential, Credential, LocalCredential


async def load_stored_credential(org_id: str | None, credential_id: str | None) -> Credential:
    if not org_id or not credential_id:
        raise ApplicationError(
            "a run using a saved model credential needs both its org and the credential's id",
            non_retryable=True,
        )
    # Imported here so a worker whose runs never use a saved credential
    # never needs the database configured.
    from app.api.db import get_session_factory
    from app.api.model_credentials import decrypt_api_key
    from app.api.models import ModelCredential, ModelCredentialKind

    async with get_session_factory()() as session:
        saved = await session.get(ModelCredential, credential_id)
    if saved is None or saved.org_id != org_id:
        raise ApplicationError(
            f"saved model credential {credential_id!r} no longer exists "
            "(it may have been deleted after the run started)",
            non_retryable=True,
        )
    api_key = decrypt_api_key(saved)
    if saved.kind == ModelCredentialKind.local:
        if not saved.api_base:
            raise ApplicationError(
                f"saved model credential {saved.name!r} has no api_base", non_retryable=True
            )
        return LocalCredential(api_base=saved.api_base, api_key=api_key)
    if not api_key:
        raise ApplicationError(
            f"saved model credential {saved.name!r} has no key", non_retryable=True
        )
    return ApiKeyCredential(api_key=api_key)
