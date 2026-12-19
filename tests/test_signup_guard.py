"""Bot protection for sign-up (app/api/signup_guard.py): the puzzle, the
email domains, the limits, the outside check and the cleanup of sign-ups
nobody finished, and how POST /v1/signup uses them."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select

from app.api import signup, signup_guard
from app.api.config import Settings
from app.api.models import SignupAttempt, UsedSignupChallenge
from app.api.routers import signup as signup_router
from tests.test_signup import INDIVIDUALS, PLATFORM, solved_proof


@pytest.fixture(autouse=True)
def stable_key():
    """One secrets key for the whole test: the default test settings make
    a new key on every read, and sign-up's hashes and puzzle signatures
    need the same one each time (as in a real deployment)."""
    from cryptography.fernet import Fernet

    from app.api import secrets

    key = Fernet.generate_key().decode()
    secrets.set_key_provider(lambda: [key])
    yield key
    secrets.set_key_provider(None)


@pytest.fixture
def small(tmp_path) -> Settings:
    """Sign-up open, with a puzzle small enough for tests."""
    admin = tmp_path / "admin.pat"
    admin.write_text("admin-pat")
    members = tmp_path / "members.pat"
    members.write_text("members-pat")
    return Settings(
        signup_enabled=True,
        signup_kinds="individual,org",
        signup_individuals_org_id=INDIVIDUALS,
        terms_url="https://example.com/terms",
        privacy_url="https://example.com/privacy",
        terms_version="3",
        member_invites="email",
        zitadel_admin_token_path=str(admin),
        zitadel_api_token_path=str(members),
        zitadel_api_url="http://zitadel:8080",
        platform_org_id=PLATFORM,
        signup_pow_max_number=2000,
    )


def _proof(made: signup_guard.Challenge, number: int | None = None) -> dict:
    return {
        "algorithm": made.algorithm,
        "challenge": made.challenge,
        "salt": made.salt,
        "signature": made.signature,
        "number": signup_guard.solve(made) if number is None else number,
    }


# --- the puzzle -------------------------------------------------------------------


def test_a_solved_puzzle_passes(small):
    made = signup_guard.make_challenge(small)
    assert made.maxnumber == 2000
    assert signup_guard.check_solution(_proof(made)) == made.challenge


@pytest.mark.parametrize(
    "spoil, reason",
    [
        (lambda p: None, "pow_missing"),
        (lambda p: {**p, "number": "x"}, "pow_malformed"),
        (lambda p: {k: v for k, v in p.items() if k != "salt"}, "pow_malformed"),
        (lambda p: {**p, "signature": "0" * 64}, "pow_forged"),
        (lambda p: {**p, "algorithm": "SHA-1"}, "pow_forged"),
        (lambda p: {**p, "number": p["number"] + 1}, "pow_wrong"),
    ],
)
def test_a_wrong_or_forged_answer_is_refused(small, spoil, reason):
    proof = _proof(signup_guard.make_challenge(small))
    with pytest.raises(signup_guard.SignupRefused) as refused:
        signup_guard.check_solution(spoil(proof))
    assert refused.value.reason == reason


def test_a_puzzle_this_server_made_with_another_salt_is_forged(small):
    made = signup_guard.make_challenge(small)
    proof = _proof(made)
    salt = proof["salt"]
    proof["salt"] = ("1" if salt[0] == "0" else "0") + salt[1:]
    with pytest.raises(signup_guard.SignupRefused) as refused:
        signup_guard.check_solution(proof)
    assert refused.value.reason == "pow_wrong"


def test_an_old_puzzle_is_refused(small):
    made = signup_guard.make_challenge(small, now=time.time() - 3600)
    with pytest.raises(signup_guard.SignupRefused) as refused:
        signup_guard.check_solution(_proof(made))
    assert refused.value.reason == "pow_expired"


async def test_a_puzzle_is_spent_once(small, sqlite_session_factory):
    made = signup_guard.make_challenge(small)
    await signup_guard.spend_challenge(sqlite_session_factory, made.challenge, small)
    with pytest.raises(signup_guard.SignupRefused) as refused:
        await signup_guard.spend_challenge(sqlite_session_factory, made.challenge, small)
    assert refused.value.reason == "pow_reused"


# --- domains ----------------------------------------------------------------------


def test_throwaway_mail_domains_are_refused(small):
    assert len(signup_guard._disposable()) > 10_000
    for email in ("bot@mailinator.com", "bot@x.mailinator.com", "Bot@MAILINATOR.COM"):
        with pytest.raises(signup_guard.SignupRefused) as refused:
            signup_guard.check_domain(small, email)
        assert refused.value.reason == "domain_blocked"
    signup_guard.check_domain(small, "dana@acme.example")


def test_the_admin_can_block_and_allow_domains(small):
    blocked = small.model_copy(update={"signup_blocked_domains": "spam.example, @junk.example"})
    with pytest.raises(signup_guard.SignupRefused):
        signup_guard.check_domain(blocked, "a@junk.example")
    allowed = small.model_copy(update={"signup_allowed_domains": "acme.example"})
    signup_guard.check_domain(allowed, "dana@acme.example")
    signup_guard.check_domain(allowed, "dana@eu.acme.example")
    with pytest.raises(signup_guard.SignupRefused) as refused:
        signup_guard.check_domain(allowed, "dana@other.example")
    assert refused.value.reason == "domain_not_allowed"


# --- limits -----------------------------------------------------------------------


async def _attempts(factory, n, *, email="a@acme.example", ip="10.0.0.1", outcome="created"):
    for _ in range(n):
        await signup_guard.record_attempt(
            factory,
            kind="individual",
            email_hash=signup_guard.keyed_hash(email),
            domain=signup_guard.email_domain(email),
            ip_hash=signup_guard.keyed_hash(ip),
            outcome=outcome,
        )


async def _limit(factory, settings, email="a@acme.example", ip="10.0.0.1"):
    async with factory() as session:
        await signup_guard.check_limits(
            session,
            settings,
            signup_guard.keyed_hash(email),
            signup_guard.email_domain(email),
            signup_guard.keyed_hash(ip),
        )


@pytest.mark.parametrize(
    "update, reason, other_email, other_ip",
    [
        ({"signup_max_per_email_per_day": 2}, "limit_email", False, True),
        ({"signup_max_per_ip_per_hour": 2}, "limit_address", True, False),
        ({"signup_max_per_domain_per_hour": 2}, "limit_domain", True, True),
        ({"signup_max_per_hour": 2}, "limit_server", True, True),
    ],
)
async def test_each_limit_holds(
    small, sqlite_session_factory, update, reason, other_email, other_ip
):
    limits = small.model_copy(
        update={
            "signup_max_per_hour": 100,
            "signup_max_per_ip_per_hour": 100,
            "signup_max_per_email_per_day": 100,
            "signup_max_per_domain_per_hour": 100,
            **update,
        }
    )
    await _attempts(sqlite_session_factory, 2)
    email = "b@acme.example" if other_email else "a@acme.example"
    if reason == "limit_server":
        email = "b@other.example"
    ip = "10.0.0.2" if other_ip else "10.0.0.1"
    with pytest.raises(signup_guard.SignupRefused) as refused:
        await _limit(sqlite_session_factory, limits, email, ip)
    assert refused.value.reason == reason


async def test_refused_attempts_are_not_kept_or_counted(small, sqlite_session_factory):
    limits = small.model_copy(update={"signup_max_per_email_per_day": 1})
    await _attempts(sqlite_session_factory, 5, outcome="refused")
    await _limit(sqlite_session_factory, limits)
    async with sqlite_session_factory() as session:
        assert (await session.scalars(select(SignupAttempt))).all() == []


# --- the outside check ------------------------------------------------------------


def _captcha(small, tmp_path, provider="turnstile") -> Settings:
    secret = tmp_path / "captcha.secret"
    secret.write_text("s3cret\n")
    return small.model_copy(
        update={
            "signup_captcha": provider,
            "signup_captcha_site_key": "site-1",
            "signup_captcha_secret_path": str(secret),
        }
    )


async def test_the_outside_check_is_off_unless_set_up(small):
    assert signup_guard.captcha_offered(small) is None
    await signup_guard.check_captcha(small, None, None)  # nothing asked
    half = small.model_copy(update={"signup_captcha": "turnstile"})
    assert signup_guard.captcha_offered(half) is None


@pytest.mark.parametrize("provider", ["turnstile", "recaptcha"])
async def test_the_outside_check_is_verified_on_the_server(small, tmp_path, provider):
    on = _captcha(small, tmp_path, provider)
    assert signup_guard.captcha_offered(on) == (provider, "site-1")
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.content.decode()))
        ok = b"response=good" in request.content
        return httpx.Response(200, json={"success": ok})

    transport = httpx.MockTransport(handler)
    await signup_guard.check_captcha(on, "good", "10.0.0.1", transport=transport)
    assert seen[0][0] == signup_guard.CAPTCHA_URLS[provider]
    assert "secret=s3cret" in seen[0][1] and "remoteip=10.0.0.1" in seen[0][1]
    for token, reason in ((None, "captcha_missing"), ("bad", "captcha_failed")):
        with pytest.raises(signup_guard.SignupRefused) as refused:
            await signup_guard.check_captcha(on, token, None, transport=transport)
        assert refused.value.reason == reason


# --- removing sign-ups nobody finished --------------------------------------------


async def _created(factory, kind, user_id, org_id=None, hours_ago=30):
    async with factory() as session:
        session.add(
            SignupAttempt(
                kind=kind,
                email_hash="h",
                domain="acme.example",
                outcome="created",
                user_id=user_id,
                org_id=org_id,
                created_at=datetime.now(timezone.utc) - timedelta(hours=hours_ago),
            )
        )
        await session.commit()


async def test_the_sweep_removes_only_unfinished_old_sign_ups(small, sqlite_session_factory):
    await _created(sqlite_session_factory, "org", "u-new", "org-new")  # never opened
    await _created(sqlite_session_factory, "individual", "u-done")  # set a password
    await _created(sqlite_session_factory, "individual", "u-gone")  # already deleted
    await _created(sqlite_session_factory, "org", "u-kept", "org-kept")  # others joined
    await _created(sqlite_session_factory, "individual", "u-young", hours_ago=2)
    async with sqlite_session_factory() as session:
        session.add(
            UsedSignupChallenge(
                challenge="old", expires_at=datetime.now(timezone.utc) - timedelta(minutes=1)
            )
        )
        await session.commit()
    states = {"u-new": "initial", "u-done": "active", "u-kept": "initial", "u-young": "initial"}
    removed = []

    async def user_state(user_id):
        return states.get(user_id)

    async def remove(kind, user_id, org_id):
        if org_id == "org-kept":
            return False
        removed.append((kind, user_id, org_id))
        return True

    count = await signup_guard.sweep_unverified(
        sqlite_session_factory, small, user_state=user_state, remove=remove
    )
    assert count == 1 and removed == [("org", "u-new", "org-new")]
    async with sqlite_session_factory() as session:
        rows = {r.user_id: r for r in (await session.scalars(select(SignupAttempt))).all()}
        assert rows["u-new"].removed_at and rows["u-gone"].removed_at
        assert rows["u-done"].verified_at and rows["u-kept"].verified_at
        assert not rows["u-young"].removed_at and not rows["u-young"].verified_at
        assert (await session.scalars(select(UsedSignupChallenge))).all() == []
    # A second run has nothing left to do.
    assert (
        await signup_guard.sweep_unverified(
            sqlite_session_factory, small, user_state=user_state, remove=remove
        )
        == 0
    )


async def test_the_sweep_keeps_going_when_zitadel_cant_answer(small, sqlite_session_factory):
    await _created(sqlite_session_factory, "individual", "u-1")

    async def user_state(user_id):
        raise RuntimeError("zitadel is down")

    async def remove(kind, user_id, org_id):
        raise AssertionError("not called")

    assert (
        await signup_guard.sweep_unverified(
            sqlite_session_factory, small, user_state=user_state, remove=remove
        )
        == 0
    )


# --- the endpoints ----------------------------------------------------------------


def _form(**overrides) -> dict:
    form = {
        "kind": "individual",
        "email": "dana@acme.example",
        "given_name": "Dana",
        "family_name": "Levi",
        "accept_terms": True,
        "accept_privacy": True,
        "terms_version": "3",
    }
    form.update(overrides)
    return form


@pytest.fixture
def open_api(monkeypatch, small):
    made = []

    async def fake_sign_up(settings, **kwargs):
        made.append(kwargs["email"])
        return signup.SignupResult(kind=kwargs["kind"], user_id=f"u-{len(made)}", org_id=None)

    monkeypatch.setattr(signup, "sign_up", fake_sign_up)
    monkeypatch.setattr(signup_router, "get_settings", lambda: small)
    return made


async def test_the_challenge_is_public_only_while_sign_up_is_open(api_client):
    assert (await api_client.get("/v1/signup/challenge")).status_code == 404


async def test_the_page_info_names_the_outside_check(api_client, monkeypatch, small, tmp_path):
    monkeypatch.setattr(signup_router, "get_settings", lambda: _captcha(small, tmp_path))
    info = (await api_client.get("/v1/signup")).json()
    assert info["captcha"] == {"provider": "turnstile", "site_key": "site-1"}


async def test_without_a_solved_puzzle_nothing_is_made(api_client, open_api):
    resp = await api_client.post("/v1/signup", json=_form())
    assert resp.status_code == 400 and open_api == []


async def test_a_solved_puzzle_works_once(api_client, open_api, sqlite_session_factory):
    proof = await solved_proof(api_client)
    assert (await api_client.post("/v1/signup", json=_form(proof=proof))).status_code == 202
    again = await api_client.post("/v1/signup", json=_form(proof=proof))
    assert again.status_code == 400 and open_api == ["dana@acme.example"]


async def test_a_throwaway_address_is_refused(api_client, open_api):
    proof = await solved_proof(api_client)
    resp = await api_client.post(
        "/v1/signup", json=_form(email="bot@mailinator.com", proof=proof)
    )
    assert resp.status_code == 400 and open_api == []


async def test_the_limits_answer_429(api_client, open_api, monkeypatch, small):
    capped = small.model_copy(update={"signup_max_per_email_per_day": 1})
    monkeypatch.setattr(signup_router, "get_settings", lambda: capped)
    first = await api_client.post("/v1/signup", json=_form(proof=await solved_proof(api_client)))
    assert first.status_code == 202
    second = await api_client.post("/v1/signup", json=_form(proof=await solved_proof(api_client)))
    assert second.status_code == 429 and len(open_api) == 1


def test_the_pages_allow_the_outside_check_only_when_it_is_on():
    from app.api.routers.web import content_security_policy

    plain = content_security_policy("https://auth.example.org")
    assert "frame-src" not in plain and "cloudflare" not in plain
    on = content_security_policy("https://auth.example.org", "turnstile")
    assert "script-src 'self' https://challenges.cloudflare.com;" in on
    assert "frame-src https://challenges.cloudflare.com;" in on
    assert "google" in content_security_policy("https://auth.example.org", "recaptcha")
