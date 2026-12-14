"""Encryption of Temporal payloads (app/durable/codec.py)."""

import pytest
from cryptography.fernet import Fernet
from temporalio.api.common.v1 import Payload

from app.api import secrets
from app.api.config import Settings
from app.durable import codec
from app.durable.workflows import SwarmAgentConfig, SwarmWorkflowInput

SECRET = "sk-inline-secret-key-1234"


def _key() -> str:
    return Fernet.generate_key().decode()


def _settings(monkeypatch, **values):
    monkeypatch.setattr(codec, "get_settings", lambda: Settings(**values))
    monkeypatch.setattr(secrets, "get_settings", lambda: Settings(**values))
    secrets.reload_keys()


def _workflow_input() -> SwarmWorkflowInput:
    return SwarmWorkflowInput(
        task="summarize the quarterly numbers",
        agents=[SwarmAgentConfig(name="a", model="m", system_prompt="s")],
        credential_kind="api_key",
        api_key=SECRET,
    )


async def test_converter_encrypts_and_round_trips_workflow_input(monkeypatch):
    _settings(monkeypatch, secrets_keys=_key())
    converter = codec.data_converter()

    payloads = await converter.encode([_workflow_input()])
    assert payloads[0].metadata["encoding"] == codec.ENCODING
    raw = payloads[0].SerializeToString()
    assert SECRET.encode() not in raw
    assert b"quarterly" not in raw

    [decoded] = await converter.decode(payloads, [SwarmWorkflowInput])
    assert decoded == _workflow_input()


async def test_plain_payloads_from_before_encryption_still_decode(monkeypatch):
    _settings(monkeypatch, secrets_keys=_key())
    plain = Payload(metadata={"encoding": b"json/plain"}, data=b'"hello"')
    assert await codec.EncryptionCodec([_key()]).decode([plain]) == [plain]


async def test_older_key_still_decrypts_after_rotation():
    old, new = _key(), _key()
    encoded = await codec.EncryptionCodec([old]).encode([Payload(data=b"x")])
    assert encoded[0].metadata[codec.KEY_ID_METADATA] == codec._key_id(old)
    [decoded] = await codec.EncryptionCodec([new, old]).decode(encoded)
    assert decoded.data == b"x"


async def test_unknown_key_is_a_clear_error():
    encoded = await codec.EncryptionCodec([_key()]).encode([Payload(data=b"x")])
    with pytest.raises(ValueError, match="could not be decrypted"):
        await codec.EncryptionCodec([_key()]).decode(encoded)


def test_own_temporal_keys_win_over_the_secrets_ring(monkeypatch):
    own, ring = _key(), _key()
    _settings(monkeypatch, secrets_keys=ring, temporal_payload_keys=own)
    assert codec.payload_keys() == [own]
    _settings(monkeypatch, secrets_keys=ring)
    assert codec.payload_keys() == [ring]


def test_modes(monkeypatch):
    _settings(monkeypatch)  # no key anywhere
    assert codec.payload_codec() is None  # auto: off, with a warning
    _settings(monkeypatch, temporal_payload_encryption="required")
    with pytest.raises(codec.PayloadKeysNotConfiguredError):
        codec.payload_codec()
    _settings(monkeypatch, secrets_keys=_key(), temporal_payload_encryption="off")
    assert codec.payload_codec() is None
    _settings(monkeypatch, secrets_keys=_key())
    assert isinstance(codec.payload_codec(), codec.EncryptionCodec)


def test_invalid_key_is_refused():
    with pytest.raises(codec.PayloadKeysNotConfiguredError):
        codec.EncryptionCodec(["not-a-fernet-key"])
