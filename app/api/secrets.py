"""Encrypts connector credentials (a GitHub token, a Slack bot token,
...) at rest in Postgres, using `SWARMFORGE_SECRETS_KEY`.

This is deliberately separate from how LLM run credentials are handled
(see app/providers' no-stored-credentials rule): a connector credential
has no per-request caller to supply it fresh each time — the platform
itself uses it later, unattended, to react to a webhook or post to
Slack — so it has to be stored somewhere, and encrypting it at rest
(rather than storing it in plaintext, the way the local-dev-only
Postgres/Temporal passwords in docker-compose.yml are) is the minimum
bar for something that's actually a third-party access credential.
"""

from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from app.api.config import get_settings


class SecretsNotConfiguredError(Exception):
    """Raised when SWARMFORGE_SECRETS_KEY isn't set — connector
    credentials can't be stored or read without it.
    """


@lru_cache(maxsize=1)
def _fernet() -> Fernet:
    key = get_settings().secrets_key
    if not key:
        raise SecretsNotConfiguredError(
            "SWARMFORGE_SECRETS_KEY is not set; generate one with "
            "`python -c \"from cryptography.fernet import Fernet; "
            'print(Fernet.generate_key().decode())"` and set it before '
            "storing or reading connector credentials"
        )
    return Fernet(key.encode())


def encrypt_secret(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt_secret(ciphertext: str) -> str:
    try:
        return _fernet().decrypt(ciphertext.encode()).decode()
    except InvalidToken as exc:
        raise ValueError("stored secret could not be decrypted with the current key") from exc
