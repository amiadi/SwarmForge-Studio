"""Encrypts every payload SwarmForge hands to Temporal.

Temporal stores each workflow's input, every activity's input and
result, and the workflow's result in its own database, and shows them in
its web UI. Without this, that includes a run's task text, every agent's
output and — for a run started with an inline key — the key itself.

`EncryptionCodec` is a Temporal payload codec: the client (API side) and
the worker run each payload through it on the way out and back in, so
the Temporal server only ever sees ciphertext. Error messages are
encrypted too (`DefaultFailureConverterWithEncodedAttributes`). In the
Temporal UI a payload then shows as `binary/encrypted` data.

The cipher is Fernet with a key ring, like app/api/secrets.py, and by
default it uses that same ring (`SWARMFORGE_SECRETS_KEYS`); set
`SWARMFORGE_TEMPORAL_PAYLOAD_KEYS` to give Temporal its own keys. New
payloads use the primary key; older keys still decrypt, so a rotation
keeps every workflow still in Temporal's history readable as long as the
old key stays in the ring for Temporal's retention period.

Payloads written before encryption was turned on (no `binary/encrypted`
marker) are passed through unchanged, so runs started earlier still read
back. `SWARMFORGE_TEMPORAL_PAYLOAD_ENCRYPTION`: "auto" (the default)
encrypts when a key is configured, "required" refuses to build a client
or worker without one, "off" never encrypts.
"""

import dataclasses
import hashlib
import logging
from collections.abc import Sequence

import temporalio.converter
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from temporalio.api.common.v1 import Payload

from app.api.config import get_settings

logger = logging.getLogger(__name__)

ENCODING = b"binary/encrypted"
KEY_ID_METADATA = "encryption-key-id"


class PayloadKeysNotConfiguredError(RuntimeError):
    pass


_warned_unencrypted = False


def _key_id(key: str) -> bytes:
    return hashlib.sha256(key.encode()).hexdigest()[:12].encode()


class EncryptionCodec(temporalio.converter.PayloadCodec):
    def __init__(self, keys: Sequence[str]):
        if not keys:
            raise PayloadKeysNotConfiguredError("EncryptionCodec needs at least one key")
        try:
            fernets = [Fernet(key.encode()) for key in keys]
        except ValueError as exc:
            raise PayloadKeysNotConfiguredError(
                "a Temporal payload key is not a valid Fernet key (32 url-safe base64 bytes)"
            ) from exc
        self._fernet = MultiFernet(fernets)
        self._key_id = _key_id(keys[0])

    async def encode(self, payloads: Sequence[Payload]) -> list[Payload]:
        return [
            Payload(
                metadata={"encoding": ENCODING, KEY_ID_METADATA: self._key_id},
                data=self._fernet.encrypt(payload.SerializeToString()),
            )
            for payload in payloads
        ]

    async def decode(self, payloads: Sequence[Payload]) -> list[Payload]:
        decoded = []
        for payload in payloads:
            if payload.metadata.get("encoding") != ENCODING:
                decoded.append(payload)  # written before encryption was on
                continue
            try:
                plaintext = self._fernet.decrypt(payload.data)
            except InvalidToken as exc:
                raise ValueError(
                    "a Temporal payload could not be decrypted with any configured key "
                    f"(it was encrypted with key {payload.metadata.get(KEY_ID_METADATA, b'?')!r})"
                ) from exc
            decoded.append(Payload.FromString(plaintext))
        return decoded


def _split(raw: str) -> list[str]:
    return [part.strip() for part in raw.replace("\n", ",").split(",") if part.strip()]


def payload_keys() -> list[str]:
    settings = get_settings()
    if settings.temporal_payload_keys:
        return _split(settings.temporal_payload_keys)
    from app.api import secrets

    return secrets.configured_keys()


def payload_codec() -> EncryptionCodec | None:
    mode = get_settings().temporal_payload_encryption
    if mode == "off":
        return None
    keys = payload_keys()
    if not keys:
        if mode == "required":
            raise PayloadKeysNotConfiguredError(
                "SWARMFORGE_TEMPORAL_PAYLOAD_ENCRYPTION=required, but no key is configured "
                "(set SWARMFORGE_SECRETS_KEYS or SWARMFORGE_TEMPORAL_PAYLOAD_KEYS)"
            )
        global _warned_unencrypted
        if not _warned_unencrypted:
            _warned_unencrypted = True
            logger.warning(
                "no secrets key configured: Temporal payloads (run tasks, results, inline "
                "credentials) are stored unencrypted in Temporal's history"
            )
        return None
    return EncryptionCodec(keys)


def data_converter() -> temporalio.converter.DataConverter:
    """The converter every SwarmForge Temporal client and worker uses."""
    codec = payload_codec()
    if codec is None:
        return temporalio.converter.default()
    return dataclasses.replace(
        temporalio.converter.default(),
        payload_codec=codec,
        failure_converter_class=temporalio.converter.DefaultFailureConverterWithEncodedAttributes,
    )
