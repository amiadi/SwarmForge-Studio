"""Sign-up in the installer: answers, what the API is given, and the
step that makes the individuals' org (deploy/ensure_signup.py)."""

from __future__ import annotations

import httpx
import pytest

from deploy import ensure_signup
from installer import adminapi, config, render
from tests.test_installer_render import IMAGES, SECRETS, STATE, answers

ON = {
    "signup": {
        "enabled": True,
        "kinds": ["individual", "org"],
        "terms_url": "https://example.com/terms",
        "privacy_url": "https://example.com/privacy",
        "terms_version": "2026-12",
    }
}


def test_off_by_default_and_the_api_is_told_so(tmp_path):
    a = answers()
    assert not config.signup_enabled(a)
    assert config.validate(a) == []
    env = render.compose_env(a, SECRETS, STATE, tmp_path, IMAGES)
    assert env["SWARMFORGE_SIGNUP_ENABLED"] == "false"
    assert env["SWARMFORGE_SIGNUP_KINDS"] == ""
    assert env["SWARMFORGE_TERMS_URL"] == ""


def test_on_needs_https_terms_and_privacy_and_known_kinds():
    errors = config.validate(answers(signup={"enabled": True}))
    assert any("signup.terms_url" in e for e in errors)
    assert any("signup.privacy_url" in e for e in errors)
    bad = answers(**ON)
    bad["signup"]["kinds"] = ["everyone"]
    bad["signup"]["terms_url"] = "http://example.com/terms"
    errors = config.validate(bad)
    assert any("signup.kinds" in e for e in errors)
    assert any("signup.terms_url" in e for e in errors)
    assert config.validate(answers(**ON)) == []


def test_on_gives_the_api_the_settings_and_the_individuals_org(tmp_path):
    state = {**STATE, "signup": {"individuals_org_id": "org-ind"}}
    env = render.compose_env(answers(**ON), SECRETS, state, tmp_path, IMAGES)
    assert env["SWARMFORGE_SIGNUP_ENABLED"] == "true"
    assert env["SWARMFORGE_SIGNUP_KINDS"] == "individual,org"
    assert env["SWARMFORGE_SIGNUP_INDIVIDUALS_ORG_ID"] == "org-ind"
    assert env["SWARMFORGE_TERMS_URL"] == "https://example.com/terms"
    assert env["SWARMFORGE_TERMS_VERSION"] == "2026-12"
    values = render.signup_values(answers(**ON), state)
    assert values["enabled"] is True and values["individualsOrgId"] == "org-ind"


def test_the_step_runs_with_the_admin_api_token():
    assert "deploy.ensure_signup" in adminapi.shell("signup")


def _client(handler) -> httpx.Client:
    return httpx.Client(base_url="http://zitadel", transport=httpx.MockTransport(handler))


def test_makes_the_org_once_and_keeps_it_by_id():
    made = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/organizations":
            made.append(request.content)
            return httpx.Response(200, json={"organizationId": "org-ind"})
        if request.url.path == "/management/v1/orgs/me":
            found = request.headers.get("x-zitadel-orgid") == "org-ind"
            return httpx.Response(200 if found else 404, json={})
        return httpx.Response(404)

    with _client(handler) as client:
        assert ensure_signup.ensure(client, None) == ("org-ind", True)
        assert ensure_signup.ensure(client, "org-ind") == ("org-ind", False)
        # A kept id whose org is gone: made again.
        assert ensure_signup.ensure(client, "org-gone") == ("org-ind", True)
    assert len(made) == 2


def test_never_adopts_an_org_it_did_not_make():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"message": "Organisation already exists"})

    with _client(handler) as client, pytest.raises(ensure_signup.SignupSetupError):
        ensure_signup.ensure(client, None)


def test_bot_protection_answers_reach_the_api(tmp_path):
    a = answers(**ON)
    a["signup"]["allowed_domains"] = ["example.com", "Acme.co.il"]
    a["signup"]["blocked_domains"] = ["spam.example"]
    a["signup"]["max_per_hour"] = 20
    assert config.validate(a) == []
    state = {**STATE, "signup": {"individuals_org_id": "org-ind"}}
    env = render.compose_env(a, SECRETS, state, tmp_path, IMAGES)
    assert env["SWARMFORGE_SIGNUP_ALLOWED_DOMAINS"] == "example.com,Acme.co.il"
    assert env["SWARMFORGE_SIGNUP_BLOCKED_DOMAINS"] == "spam.example"
    assert env["SWARMFORGE_SIGNUP_MAX_PER_HOUR"] == "20"
    assert render.signup_values(a, state)["maxPerHour"] == 20
    # Defaults when the answers leave them out.
    env = render.compose_env(answers(**ON), SECRETS, state, tmp_path, IMAGES)
    assert env["SWARMFORGE_SIGNUP_ALLOWED_DOMAINS"] == ""
    assert env["SWARMFORGE_SIGNUP_MAX_PER_HOUR"] == "50"


def test_bot_protection_answers_are_checked():
    a = answers(**ON)
    a["signup"]["allowed_domains"] = ["not a domain"]
    a["signup"]["blocked_domains"] = "spam.example"
    a["signup"]["max_per_hour"] = -1
    errors = config.validate(a)
    assert any("signup.allowed_domains" in e for e in errors)
    assert any("signup.blocked_domains" in e for e in errors)
    assert any("signup.max_per_hour" in e for e in errors)
