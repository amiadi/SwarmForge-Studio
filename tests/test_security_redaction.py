"""Secret redaction in logs and audit details (app/security/redaction.py)."""

import logging

import pytest

from app.security import redaction
from app.security.redaction import REDACTED, redact, redact_mapping


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("Authorization: Bearer abcdefghijklmnop123", "abcdefghijklmnop123"),
        ("key sk-proj-abcdefghijklmnopqrstuv", "sk-proj-abcdefghijklmnopqrstuv"),
        ("slack xoxb-1234-5678-abcdefghijkl", "xoxb-1234-5678-abcdefghijkl"),
        ("gh token ghp_abcdefghijklmnopqrstuvwxyz0123", "ghp_abcdefghijklmnopqrstuvwxyz0123"),
        ("aws AKIAABCDEFGHIJKLMNOP", "AKIAABCDEFGHIJKLMNOP"),
        ("?access_token=s3cr3tvalue&x=1", "s3cr3tvalue"),
        ('{"api_key": "abcd1234efgh"}', "abcd1234efgh"),
        ("password=hunter2!", "hunter2!"),
        ("postgresql://user:dbpassword@db:5432/x", "dbpassword"),
        (
            "jwt eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ1In0.c2lnbmF0dXJlLXZhbHVl",
            "eyJzdWIiOiJ1In0",
        ),
    ],
)
def test_redacts_common_secret_shapes(text, secret):
    cleaned = redact(text)
    assert secret not in cleaned
    assert REDACTED in cleaned
    assert f"{REDACTED}]" not in cleaned


def test_leaves_ordinary_text_alone():
    text = "run 42 finished in 3.2s for swarm planner (tokens used: 1200)"
    assert redact(text) == text


def test_redacting_twice_is_stable():
    once = redact("token=abcdefgh")
    assert redact(once) == once


def test_redact_mapping_drops_secret_named_keys_and_truncates():
    cleaned = redact_mapping(
        {
            "name": "repo",
            "secret": {"token": "abc"},
            "nested": [{"password": "p4ss"}, "Bearer abcdefghijklmnopqr"],
            "long": "x" * 5000,
            "count": 3,
        }
    )
    assert cleaned["name"] == "repo"
    assert cleaned["secret"] == REDACTED
    assert cleaned["nested"][0]["password"] == REDACTED
    assert "abcdefghijklmnopqr" not in cleaned["nested"][1]
    assert len(cleaned["long"]) < 1100
    assert cleaned["count"] == 3


def test_log_records_are_redacted(caplog):
    redaction.install_log_redaction()
    try:
        logger = logging.getLogger("swarmforge.test")
        with caplog.at_level(logging.INFO):
            logger.info("calling with %s", "api_key=abcd1234efgh")
            try:
                raise RuntimeError("failed with Bearer abcdefghijklmnop123")
            except RuntimeError:
                logger.exception("boom")
        assert "abcd1234efgh" not in caplog.text
        assert "abcdefghijklmnop123" not in caplog.text
        assert REDACTED in caplog.text
    finally:
        redaction.uninstall_log_redaction()


def test_uninstall_restores_the_previous_factory():
    before = logging.getLogRecordFactory()
    redaction.install_log_redaction()
    redaction.install_log_redaction()  # idempotent
    redaction.uninstall_log_redaction()
    assert logging.getLogRecordFactory() is before


def test_url_password_redaction_still_works_and_stays_fast_on_long_input():
    import time

    from app.security.redaction import redact

    assert redact("postgres://user:hunter22@db:5432/x") == "postgres://user:[REDACTED]@db:5432/x"
    started = time.monotonic()
    redact("a" * 200_000)
    redact("a://" + "b" * 100_000)
    assert time.monotonic() - started < 2
