"""Tests for app/api/zitadel_system.py — domain validation and JWT
assertion signing (the parts with no network call).
"""

import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.api import zitadel_system


@pytest.mark.parametrize(
    "domain",
    [
        "localhost",
        "192.168.1.50",
        "my.domain.example",
        "a",
        "xn--d1acj3b",
        "[2001:db8::1]",
    ],
)
def test_validate_domain_accepts_plain_hostnames_and_ips(domain):
    assert zitadel_system._validate_domain(domain) == domain


@pytest.mark.parametrize(
    "domain",
    [
        "",
        "   ",
        "http://evil.example",
        "evil.example/path",
        "evil example",
        "evil\texample",
        "evil\nexample",
        "user:pass@evil.example",
        "evil.example:8081",
        "a" * 254,
    ],
)
def test_validate_domain_rejects_anything_but_a_bare_host(domain):
    with pytest.raises(zitadel_system.DomainRejected):
        zitadel_system._validate_domain(domain)


def test_validate_domain_strips_surrounding_whitespace():
    assert zitadel_system._validate_domain("  my.host  ") == "my.host"


def test_sign_system_assertion_produces_a_verifiable_rs256_jwt():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()

    before = int(time.time())
    token = zitadel_system._sign_system_assertion("sys-user", private_pem, "http://localhost:8081")

    claims = jwt.decode(
        token, key.public_key(), algorithms=["RS256"], audience="http://localhost:8081"
    )
    assert claims["iss"] == "sys-user"
    assert claims["sub"] == "sys-user"
    assert claims["aud"] == "http://localhost:8081"
    assert before <= claims["iat"] <= claims["exp"]
    assert claims["exp"] - claims["iat"] == 3600


@pytest.mark.asyncio
async def test_add_instance_domain_raises_when_unconfigured():
    from app.api.config import Settings

    settings = Settings(
        zitadel_system_user_id=None,
        zitadel_system_key_path=None,
        zitadel_system_api_url=None,
    )

    with pytest.raises(zitadel_system.SystemApiNotConfigured):
        await zitadel_system.add_instance_domain(settings, "my.host")


@pytest.mark.asyncio
async def test_add_instance_domain_validates_before_touching_the_key_file():
    from app.api.config import Settings

    settings = Settings(
        zitadel_system_user_id="sys-user",
        zitadel_system_key_path="/nonexistent/key.pem",
        zitadel_system_api_url="http://zitadel:8080",
    )

    # Bad input is rejected before this would ever try (and fail) to read
    # the configured key file — confirms validation order, not just result.
    with pytest.raises(zitadel_system.DomainRejected):
        await zitadel_system.add_instance_domain(settings, "http://evil.example")
