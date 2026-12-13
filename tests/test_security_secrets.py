"""Key ring, rotation and the secrets CLI (app/api/secrets.py,
app/security/secrets_cli.py).
"""

from datetime import datetime, timezone

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.api import secrets
from app.api.config import Settings
from app.api.models import Connection, ConnectionKind
from app.security import secrets_cli
from app.security.models import AuditEvent


def _use(monkeypatch, **settings):
    monkeypatch.setattr(secrets, "get_settings", lambda: Settings(**settings))
    secrets.reload_keys()


def _key() -> str:
    return Fernet.generate_key().decode()


def test_keys_list_is_primary_first(monkeypatch):
    new, old = _key(), _key()
    _use(monkeypatch, secrets_keys=f"{new}, {old}")
    assert secrets.key_fingerprints() == [
        secrets.key_fingerprint(new),
        secrets.key_fingerprint(old),
    ]


def test_legacy_single_key_is_kept_as_an_older_key(monkeypatch):
    new, legacy = _key(), _key()
    _use(monkeypatch, secrets_keys=new, secrets_key=legacy)
    assert secrets.key_fingerprints() == [
        secrets.key_fingerprint(new),
        secrets.key_fingerprint(legacy),
    ]


def test_keys_file_with_comments(monkeypatch, tmp_path):
    new, old = _key(), _key()
    path = tmp_path / "keys"
    path.write_text(f"# primary\n{new}\n\n{old}  # retiring\n")
    _use(monkeypatch, secrets_keys_file=str(path))
    assert len(secrets.key_fingerprints()) == 2


def test_nothing_configured_is_a_clear_error(monkeypatch):
    _use(monkeypatch)
    with pytest.raises(secrets.SecretsNotConfiguredError):
        secrets.encrypt_secret("x")


def test_invalid_key_is_a_clear_error(monkeypatch):
    _use(monkeypatch, secrets_keys="not-a-fernet-key")
    with pytest.raises(secrets.SecretsNotConfiguredError, match="not a valid Fernet key"):
        secrets.encrypt_secret("x")


def test_fingerprints_do_not_reveal_the_key():
    key = _key()
    assert key not in secrets.key_fingerprint(key)
    assert len(secrets.key_fingerprint(key)) == 12


def test_rotation_moves_values_to_the_new_primary(monkeypatch):
    old, new = _key(), _key()
    _use(monkeypatch, secrets_keys=old)
    stored = secrets.encrypt_secret("hunter2")
    assert secrets.is_current(stored)

    _use(monkeypatch, secrets_keys=f"{new},{old}")
    assert secrets.decrypt_secret(stored) == "hunter2"  # still readable
    assert not secrets.is_current(stored)
    rotated = secrets.rotate_secret(stored)
    assert secrets.is_current(rotated)

    _use(monkeypatch, secrets_keys=new)  # old key retired
    assert secrets.decrypt_secret(rotated) == "hunter2"
    with pytest.raises(ValueError, match="could not be decrypted"):
        secrets.decrypt_secret(stored)


def test_new_values_use_the_primary_key(monkeypatch):
    new, old = _key(), _key()
    _use(monkeypatch, secrets_keys=f"{new},{old}")
    stored = secrets.encrypt_secret("x")
    assert Fernet(new.encode()).decrypt(stored.encode()) == b"x"


def test_custom_key_provider(monkeypatch):
    key = _key()
    secrets.set_key_provider(lambda: [key])
    try:
        assert secrets.key_fingerprints() == [secrets.key_fingerprint(key)]
        stored = secrets.encrypt_secret("from a vault")
        assert Fernet(key.encode()).decrypt(stored.encode()) == b"from a vault"
    finally:
        secrets.set_key_provider(None)


# --- CLI ----------------------------------------------------------------------


async def _store_connections(factory, count):
    async with factory() as session:
        for i in range(count):
            session.add(
                Connection(
                    org_id="org-test",
                    kind=ConnectionKind.github,
                    name=f"c{i}",
                    encrypted_secret=secrets.encrypt_secret(f'{{"token": "t{i}"}}'),
                    created_at=datetime.now(timezone.utc),
                    updated_at=datetime.now(timezone.utc),
                )
            )
        await session.commit()


async def test_cli_status_rotate_and_audit(monkeypatch, sqlite_session_factory, capsys):
    old, new = _key(), _key()
    _use(monkeypatch, secrets_keys=old)
    await _store_connections(sqlite_session_factory, 3)
    _use(monkeypatch, secrets_keys=f"{new},{old}")

    assert await secrets_cli._main(["status"]) == 0
    out = capsys.readouterr().out
    assert "connections.encrypted_secret: 0 on primary, 3 on an older key" in out
    assert old not in out and new not in out

    assert await secrets_cli._main(["rotate", "--dry-run"]) == 0
    reports = await secrets_cli.scan(sqlite_session_factory)
    assert reports[0].old_key == 3  # dry run changed nothing

    assert await secrets_cli._main(["rotate"]) == 0
    reports = await secrets_cli.scan(sqlite_session_factory)
    assert (reports[0].current, reports[0].old_key) == (3, 0)

    _use(monkeypatch, secrets_keys=new)
    async with sqlite_session_factory() as session:
        rows = (await session.scalars(select(Connection))).all()
        assert sorted(secrets.decrypt_secret(r.encrypted_secret) for r in rows)[0] == (
            '{"token": "t0"}'
        )
        event = (await session.scalars(select(AuditEvent))).one()
    assert event.action == "secrets.rotate"
    assert event.org_id == "__platform__"
    assert event.details["rotated"]["connections"] == 3


async def test_cli_reports_unreadable_rows(monkeypatch, sqlite_session_factory, capsys):
    _use(monkeypatch, secrets_keys=_key())
    await _store_connections(sqlite_session_factory, 1)
    _use(monkeypatch, secrets_keys=_key())  # the key it was stored under is gone

    assert await secrets_cli._main(["status"]) == 1
    assert "1 unreadable" in capsys.readouterr().out
