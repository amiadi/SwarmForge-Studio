"""Unit tests for app/api/auth.py's token verification and RBAC.

Signs real JWTs with a throwaway RSA key and verifies them through the
real `jwt.decode(...)` call `decode_access_token` makes — only the JWKS
*lookup* is faked (no live Zitadel instance), so the cryptographic
signature check and claims parsing are exercised for real, the same way
they would be against Zitadel's own tokens.
"""

from unittest.mock import MagicMock

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.api import auth
from app.api.config import get_settings

_RESOURCE_OWNER_CLAIM = "urn:zitadel:iam:user:resourceowner:id"
_PROJECT_ROLES_CLAIM = "urn:zitadel:iam:org:project:roles"


@pytest.fixture(scope="module")
def rsa_private_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _sign(private_key, claims: dict) -> str:
    return jwt.encode(claims, private_key, algorithm="RS256")


def _base_claims(**overrides) -> dict:
    claims = {
        "sub": "user-123",
        "iss": get_settings().zitadel_issuer,
        _RESOURCE_OWNER_CLAIM: "org-abc",
        _PROJECT_ROLES_CLAIM: {"editor": {"org-abc": "Acme"}},
    }
    claims.update(overrides)
    return claims


@pytest.fixture(autouse=True)
def fake_jwks(monkeypatch, rsa_private_key):
    """Stands in for fetching Zitadel's real JWKS: returns this test's
    own public key for any token, regardless of `kid`/url.
    """
    public_key = rsa_private_key.public_key()
    fake_client = MagicMock()
    fake_client.get_signing_key_from_jwt.return_value = MagicMock(key=public_key)
    monkeypatch.setattr(auth, "_jwks_client_for", lambda jwks_url, host_header: fake_client)


def test_decode_access_token_extracts_org_and_roles(rsa_private_key):
    token = _sign(
        rsa_private_key,
        _base_claims(**{_PROJECT_ROLES_CLAIM: {"admin": {"org-abc": "Acme"}}}),
    )

    context = auth.decode_access_token(token)

    assert context.user_id == "user-123"
    assert context.org_id == "org-abc"
    assert context.roles == frozenset({"admin"})


def test_decode_access_token_without_org_gets_personal_scope_and_no_roles(rsa_private_key):
    # Phase 8: a user who isn't in any org can still sign in (to connect
    # their own services), but gets a personal scope and no roles — even
    # if the token carries a roles claim, since there's no org for those
    # roles to apply to.
    claims = _base_claims()
    del claims[_RESOURCE_OWNER_CLAIM]
    token = _sign(rsa_private_key, claims)

    context = auth.decode_access_token(token)
    assert context.org_id == auth.personal_org_id(claims["sub"])
    assert context.roles == frozenset()


def test_decode_access_token_missing_sub_raises(rsa_private_key):
    claims = _base_claims()
    del claims["sub"]
    token = _sign(rsa_private_key, claims)

    with pytest.raises(jwt.InvalidTokenError):
        auth.decode_access_token(token)


def test_decode_access_token_wrong_issuer_raises(rsa_private_key):
    token = _sign(rsa_private_key, _base_claims(iss="https://not-our-zitadel.example"))

    with pytest.raises(jwt.InvalidTokenError):
        auth.decode_access_token(token)


def test_decode_access_token_accepts_an_extra_issuer(rsa_private_key, monkeypatch):
    # Phase 9: the same Zitadel reachable at more than one address (e.g.
    # localhost and a LAN IP) issues tokens with either as `iss` — both
    # must be accepted once configured via zitadel_extra_issuers.
    extra_issuer = "http://192.168.1.50:8081"
    monkeypatch.setenv("SWARMFORGE_ZITADEL_EXTRA_ISSUERS", extra_issuer)
    token = _sign(rsa_private_key, _base_claims(iss=extra_issuer))

    context = auth.decode_access_token(token)
    assert context.user_id == "user-123"


def test_decode_access_token_missing_roles_claim_means_no_roles(rsa_private_key):
    claims = _base_claims()
    del claims[_PROJECT_ROLES_CLAIM]
    token = _sign(rsa_private_key, claims)

    context = auth.decode_access_token(token)
    assert context.roles == frozenset()


def test_decode_access_token_tampered_signature_raises(rsa_private_key):
    token = _sign(rsa_private_key, _base_claims())
    header, payload, signature = token.split(".")
    flipped_char = "A" if signature[-1] != "A" else "B"
    tampered = f"{header}.{payload}.{signature[:-1]}{flipped_char}"

    with pytest.raises(jwt.InvalidTokenError):
        auth.decode_access_token(tampered)


@pytest.mark.parametrize(
    ("roles", "minimum", "expected"),
    [
        (frozenset({"admin"}), "viewer", True),
        (frozenset({"admin"}), "editor", True),
        (frozenset({"admin"}), "admin", True),
        (frozenset({"editor"}), "admin", False),
        (frozenset({"editor"}), "editor", True),
        (frozenset({"viewer"}), "editor", False),
        (frozenset(), "viewer", False),
    ],
)
def test_has_role_at_least(roles, minimum, expected):
    context = auth.AuthContext(user_id="u", org_id="o", roles=roles)
    assert context.has_role_at_least(minimum) is expected


def test_home_org_takes_only_the_roles_granted_in_the_home_org(rsa_private_key):
    # Admin in another org, viewer at home, no X-SwarmForge-Org header:
    # the request acts in the home org, so only the home org's grant counts.
    token = _sign(
        rsa_private_key,
        _base_claims(
            **{
                _PROJECT_ROLES_CLAIM: {
                    "viewer": {"org-abc": "Acme"},
                    "admin": {"org-other": "Other"},
                }
            }
        ),
    )

    context = auth.decode_access_token(token)

    assert context.org_id == "org-abc"
    assert context.roles == frozenset({"viewer"})
    assert not context.has_role_at_least("editor")


def test_home_org_with_roles_only_in_other_orgs_has_no_role_at_home(rsa_private_key):
    token = _sign(
        rsa_private_key,
        _base_claims(**{_PROJECT_ROLES_CLAIM: {"admin": {"org-other": "Other"}}}),
    )

    context = auth.decode_access_token(token)

    assert context.org_id == "org-abc"
    assert context.roles == frozenset()


def test_home_org_ignores_a_roles_claim_entry_that_names_no_org(rsa_private_key):
    # Zitadel always maps a role to {org id: org domain}; anything else
    # proves nothing about the home org, so it grants nothing.
    token = _sign(
        rsa_private_key,
        _base_claims(**{_PROJECT_ROLES_CLAIM: {"admin": True, "editor": ["org-abc"]}}),
    )

    assert auth.decode_access_token(token).roles == frozenset()
