"""Encrypts stored credentials (a connector's GitHub or Slack token, a
user's personal Slack/Confluence tokens) at rest in Postgres.

This is deliberately separate from how LLM run credentials are handled
(see app/providers' no-stored-credentials rule): a connector credential
has no per-request caller to supply it fresh each time — the platform
itself uses it later, unattended, to react to a webhook or post to
Slack — so it has to be stored somewhere, and encrypting it at rest is
the minimum bar for something that's actually a third-party access
credential.

Phase 5 turned the single key into a **key ring**, so keys can be
rotated without losing what's already stored:

- `SWARMFORGE_SECRETS_KEYS` — comma-separated Fernet keys. The first is
  the *primary*: everything new is encrypted with it. The rest are only
  used to decrypt values written under an older key.
- `SWARMFORGE_SECRETS_KEYS_FILE` — the same list read from a file, one
  key per line (blank lines and `#` comments ignored), for a Docker or
  Kubernetes secret mounted as a file instead of an environment
  variable. Used only when `SWARMFORGE_SECRETS_KEYS` is unset.
- `SWARMFORGE_SECRETS_KEY` — the original single-key setting, still
  honored: on its own it's the primary; alongside one of the two above
  it's kept as an extra decrypt-only key, so a deployment can rotate by
  just adding `SWARMFORGE_SECRETS_KEYS=<new>` next to the old setting.

After adding a new primary key, `python -m app.security.secrets_cli
rotate` re-encrypts every stored value under it; once `status` reports
nothing left on an old key, that key can be removed. See
docs/security/key-management.md.

Where the keys come from is pluggable: `set_key_provider()` swaps the
environment/file lookup for anything that returns the key list (a cloud
KMS-unwrapped key, a Vault read, ...). The encryption itself stays
Fernet (AES-128-CBC + HMAC-SHA256) either way.
"""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.api.config import Settings, get_settings

KeyProvider = Callable[[], list[str]]


class SecretsNotConfiguredError(Exception):
    """Raised when no encryption key is configured — stored credentials
    can't be written or read without one.
    """


_NOT_CONFIGURED_MESSAGE = (
    "no secrets key is configured; generate one with "
    "`python -c \"from cryptography.fernet import Fernet; "
    'print(Fernet.generate_key().decode())"` and set SWARMFORGE_SECRETS_KEYS '
    "(or SWARMFORGE_SECRETS_KEY) before storing or reading stored credentials"
)


def _split_keys(raw: str) -> list[str]:
    keys = []
    for line in raw.replace(",", "\n").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            keys.append(line)
    return keys


def keys_from_settings(settings: Settings) -> list[str]:
    """The default key provider's logic: primary first, then older keys,
    no duplicates. Empty when nothing is configured.
    """
    keys: list[str] = []
    if settings.secrets_keys:
        keys = _split_keys(settings.secrets_keys)
    elif settings.secrets_keys_file:
        keys = _split_keys(Path(settings.secrets_keys_file).read_text())
    if settings.secrets_key and settings.secrets_key not in keys:
        keys.append(settings.secrets_key)
    return keys


def _default_key_provider() -> list[str]:
    return keys_from_settings(get_settings())


_key_provider: KeyProvider = _default_key_provider


def set_key_provider(provider: KeyProvider | None) -> None:
    """Replaces where the key ring comes from (None restores the default
    environment/file lookup). The provider returns keys primary-first.
    """
    global _key_provider
    _key_provider = provider or _default_key_provider
    _fernet.cache_clear()


def configured_keys() -> list[str]:
    """The key ring as configured, primary first; empty when none is.
    For other encryption that shares these keys (app/durable/codec.py)."""
    return _key_provider()


def _load_keys() -> list[str]:
    keys = _key_provider()
    if not keys:
        raise SecretsNotConfiguredError(_NOT_CONFIGURED_MESSAGE)
    return keys


@dataclass(frozen=True)
class _KeyRing:
    all_keys: MultiFernet
    primary: Fernet


@lru_cache(maxsize=1)
def _fernet() -> _KeyRing:
    try:
        fernets = [Fernet(key.encode()) for key in _load_keys()]
    except ValueError as exc:
        raise SecretsNotConfiguredError(
            "a configured secrets key is not a valid Fernet key (32 url-safe base64 bytes)"
        ) from exc
    return _KeyRing(all_keys=MultiFernet(fernets), primary=fernets[0])


def reload_keys() -> None:
    """Forgets the cached key ring, so the next call reads it again."""
    _fernet.cache_clear()


def key_fingerprint(key: str) -> str:
    """A short, non-reversible label for a key, safe to log or print."""
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def key_fingerprints() -> list[str]:
    """Fingerprints of the configured keys, primary first."""
    return [key_fingerprint(key) for key in _load_keys()]


def encrypt_secret(plaintext: str) -> str:
    return _fernet().all_keys.encrypt(plaintext.encode()).decode()


def decrypt_secret(ciphertext: str) -> str:
    try:
        return _fernet().all_keys.decrypt(ciphertext.encode()).decode()
    except InvalidToken as exc:
        raise ValueError("stored secret could not be decrypted with any configured key") from exc


def is_current(ciphertext: str) -> bool:
    """Whether `ciphertext` is already encrypted under the primary key."""
    try:
        _fernet().primary.decrypt(ciphertext.encode())
        return True
    except InvalidToken:
        return False


def rotate_secret(ciphertext: str) -> str:
    """Re-encrypts `ciphertext` under the primary key (decrypting it with
    whichever configured key works). Raises ValueError if none does.
    """
    try:
        return _fernet().all_keys.rotate(ciphertext.encode()).decode()
    except InvalidToken as exc:
        raise ValueError("stored secret could not be decrypted with any configured key") from exc
