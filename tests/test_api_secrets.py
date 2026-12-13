import pytest
from cryptography.fernet import Fernet

from app.api import secrets
from app.api.config import Settings


def _patch_key(monkeypatch, key: str | None) -> None:
    monkeypatch.setattr(secrets, "get_settings", lambda: Settings(secrets_key=key))
    secrets._fernet.cache_clear()


def test_encrypt_decrypt_roundtrip(monkeypatch):
    _patch_key(monkeypatch, Fernet.generate_key().decode())

    ciphertext = secrets.encrypt_secret("super-secret-token")
    assert ciphertext != "super-secret-token"
    assert secrets.decrypt_secret(ciphertext) == "super-secret-token"


def test_encrypt_raises_without_configured_key(monkeypatch):
    _patch_key(monkeypatch, None)

    with pytest.raises(secrets.SecretsNotConfiguredError):
        secrets.encrypt_secret("x")


def test_decrypt_raises_on_ciphertext_from_a_different_key(monkeypatch):
    _patch_key(monkeypatch, Fernet.generate_key().decode())
    ciphertext = secrets.encrypt_secret("super-secret-token")

    _patch_key(monkeypatch, Fernet.generate_key().decode())

    with pytest.raises(ValueError, match="could not be decrypted"):
        secrets.decrypt_secret(ciphertext)
