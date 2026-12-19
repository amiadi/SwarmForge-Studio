"""Sign-up (`/v1/signup`, app/api/signup.py), against an in-memory fake
of the parts of Zitadel's API it calls."""

import json

import httpx
import pytest

from app.admin.zitadel import ZitadelAdmin
from app.api import auth, signup
from app.api.config import Settings
from app.api.routers import signup as signup_router

PLATFORM = "org-platform"
INDIVIDUALS = "org-individuals"
PROJECT = "proj-1"


class FakeZitadel:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str, str | None, dict]] = []
        self.users: dict[str, dict] = {}
        self.orgs: dict[str, str] = {PLATFORM: "SwarmForge Platform"}
        self.project_grants: dict[str, list[str]] = {}
        self.user_grants: list[dict] = []
        self.invites: list[str] = []
        self.fail_invite = False
        self._n = 0

    def _id(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}-{self._n}"

    def handler(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get("authorization")
        org = request.headers.get("x-zitadel-orgid")
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else {}
        self.requests.append((method, path, org, body))
        if token not in ("Bearer admin-pat", "Bearer members-pat"):
            return httpx.Response(401, json={"message": "no token"})

        if path == "/v2/users" and method == "POST":
            wanted = body["queries"][0]["emailQuery"]["emailAddress"].lower()
            found = [
                {"userId": uid, "details": {"resourceOwner": u["org"]}}
                for uid, u in self.users.items()
                if u["email"].lower() == wanted
            ]
            return httpx.Response(200, json={"result": found})
        if path == "/v2/users/human":
            uid = self._id("user")
            self.users[uid] = {
                "email": body["email"]["email"],
                "org": body["organization"]["orgId"],
            }
            return httpx.Response(200, json={"userId": uid})
        if path.endswith("/invite_code"):
            if self.fail_invite:
                return httpx.Response(500, json={"message": "smtp down"})
            assert "sendCode" in body  # emailed, never returned
            self.invites.append(path.split("/")[3])
            return httpx.Response(200, json={})
        if path.startswith("/v2/users/") and method == "DELETE":
            self.users.pop(path.split("/")[3], None)
            return httpx.Response(200, json={})
        if path == "/v2/organizations":
            assert token == "Bearer admin-pat"
            if body["name"] in self.orgs.values():
                return httpx.Response(409, json={"message": "Organisation already exists"})
            oid = self._id("org")
            self.orgs[oid] = body["name"]
            return httpx.Response(200, json={"organizationId": oid})
        if path == "/management/v1/orgs/me" and method == "DELETE":
            assert token == "Bearer admin-pat"
            self.orgs.pop(org or "", None)
            self.users = {k: v for k, v in self.users.items() if v["org"] != org}
            return httpx.Response(200, json={})
        if path == "/management/v1/projects/_search":
            if org == PLATFORM:
                return httpx.Response(
                    200, json={"result": [{"id": PROJECT, "name": "SwarmForge Studio API"}]}
                )
            return httpx.Response(200, json={"result": []})
        if path == f"/management/v1/projects/{PROJECT}/grants":
            assert token == "Bearer admin-pat" and org == PLATFORM
            self.project_grants[body["grantedOrgId"]] = body["roleKeys"]
            return httpx.Response(200, json={"grantId": f"pg-{body['grantedOrgId']}"})
        if path == "/management/v1/granted_projects/_search":
            if org in self.project_grants:
                return httpx.Response(
                    200,
                    json={
                        "result": [
                            {
                                "projectId": PROJECT,
                                "projectName": "SwarmForge Studio API",
                                "grantId": f"pg-{org}",
                            }
                        ]
                    },
                )
            return httpx.Response(200, json={"result": []})
        if path.startswith("/management/v1/users/") and path.endswith("/grants"):
            self.user_grants.append({"user": path.split("/")[4], "org": org, **body})
            return httpx.Response(200, json={"userGrantId": self._id("grant")})
        return httpx.Response(404, json={"message": f"unexpected {method} {path}"})


@pytest.fixture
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
def zitadel():
    return FakeZitadel()


@pytest.fixture
def settings(tmp_path):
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
    )


async def _sign_up(settings, zitadel, **overrides):
    transport = httpx.MockTransport(zitadel.handler)
    values = dict(
        kind="org",
        email="dana@acme.example",
        given_name="Dana",
        family_name="Levi",
        org_name="Acme",
        terms_version="3",
    )
    values.update(overrides)
    return await signup.sign_up(
        settings,
        admin=ZitadelAdmin(settings, transport=transport),
        members_transport=transport,
        **values,
    )


def test_closed_by_default_and_without_terms():
    assert signup.info(Settings()).kinds == ()
    assert signup.closed_reason(Settings()) is not None
    no_terms = Settings(signup_enabled=True, zitadel_api_token_path="/x", member_invites="email")
    assert signup.info(no_terms).kinds == ()


def test_link_mode_keeps_sign_up_closed(settings):
    # In link mode the invitation link would go to whoever filled in the form.
    assert signup.info(settings.model_copy(update={"member_invites": "link"})).kinds == ()


def test_offers_only_the_kinds_it_can_do(settings):
    assert signup.info(settings).kinds == ("individual", "org")
    no_home = settings.model_copy(update={"signup_individuals_org_id": None})
    assert signup.info(no_home).kinds == ("org",)
    only_people = settings.model_copy(update={"signup_kinds": "individual"})
    assert signup.info(only_people).kinds == ("individual",)


async def test_an_org_sign_up_makes_the_org_grants_the_project_and_invites_its_admin(
    settings, zitadel
):
    result = await _sign_up(settings, zitadel)

    assert result.kind == "org" and result.created
    org_id = result.org_id
    assert zitadel.orgs[org_id] == "Acme"
    assert zitadel.project_grants[org_id] == ["admin", "editor", "viewer"]
    assert "system_admin" not in zitadel.project_grants[org_id]
    assert zitadel.users[result.user_id] == {"email": "dana@acme.example", "org": org_id}
    grant = zitadel.user_grants[0]
    assert grant["user"] == result.user_id and grant["roleKeys"] == ["admin"]
    assert grant["projectGrantId"] == f"pg-{org_id}"
    assert zitadel.invites == [result.user_id]


async def test_an_individual_gets_an_account_with_no_role(settings, zitadel):
    result = await _sign_up(settings, zitadel, kind="individual", org_name=None)

    assert result.kind == "individual" and result.org_id is None
    assert zitadel.users[result.user_id]["org"] == INDIVIDUALS
    assert zitadel.user_grants == []
    assert zitadel.invites == [result.user_id]
    assert not any(path == "/v2/organizations" for _, path, _, _ in zitadel.requests)


async def test_a_known_address_gets_the_same_answer_and_nothing_happens(settings, zitadel):
    zitadel.users["user-old"] = {"email": "Dana@Acme.example", "org": "org-x"}

    result = await _sign_up(settings, zitadel)

    assert not result.created
    assert zitadel.invites == []
    assert list(zitadel.orgs) == [PLATFORM]


async def test_a_taken_org_name_is_a_conflict(settings, zitadel):
    with pytest.raises(signup.SignupConflict):
        await _sign_up(settings, zitadel, org_name="SwarmForge Platform")


async def test_a_failed_invitation_undoes_the_org(settings, zitadel):
    zitadel.fail_invite = True
    with pytest.raises(signup.SignupFailed):
        await _sign_up(settings, zitadel)
    assert list(zitadel.orgs) == [PLATFORM]


async def test_a_failed_invitation_undoes_the_individual(settings, zitadel):
    zitadel.fail_invite = True
    with pytest.raises(signup.SignupFailed):
        await _sign_up(settings, zitadel, kind="individual", org_name=None)
    assert zitadel.users == {}


async def test_old_terms_or_a_closed_kind_are_refused(settings, zitadel):
    with pytest.raises(signup.SignupOutdated):
        await _sign_up(settings, zitadel, terms_version="2")
    closed = settings.model_copy(update={"signup_kinds": "individual"})
    with pytest.raises(signup.SignupClosed):
        await _sign_up(closed, zitadel)
    assert zitadel.requests == []


async def test_the_platform_org_is_never_deleted_and_system_admin_never_granted(settings):
    admin = ZitadelAdmin(settings, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    with pytest.raises(ValueError):
        await admin.delete_org(PLATFORM)
    with pytest.raises(ValueError):
        await admin.grant_project_to_org("org-x", ("admin", "system_admin"))


def test_people_in_the_individuals_org_work_in_their_personal_space(monkeypatch):
    individuals = Settings(signup_individuals_org_id=INDIVIDUALS)
    monkeypatch.setattr(auth, "get_settings", lambda: individuals)
    claims = {"sub": "u1", "urn:zitadel:iam:user:resourceowner:id": INDIVIDUALS}
    assert auth.home_org(claims) is None
    choices = auth.org_choices(claims)
    assert [c.id for c in choices] == ["personal"]
    assert choices[0].home
    other = {"sub": "u2", "urn:zitadel:iam:user:resourceowner:id": "org-acme"}
    assert auth.home_org(other) == "org-acme"


# --- the endpoints ------------------------------------------------------------


async def test_the_page_info_is_public_and_closed_by_default(api_client):
    resp = await api_client.get("/v1/signup")
    assert resp.status_code == 200
    assert resp.json()["open"] is False and resp.json()["kinds"] == []


async def test_posting_while_closed_is_404(api_client):
    resp = await api_client.post(
        "/v1/signup",
        json={
            "kind": "individual",
            "email": "a@b.example",
            "given_name": "A",
            "family_name": "B",
            "accept_terms": True,
            "accept_privacy": True,
            "terms_version": "1",
        },
    )
    assert resp.status_code == 404


async def test_terms_must_be_accepted(api_client):
    resp = await api_client.post(
        "/v1/signup",
        json={
            "kind": "org",
            "email": "a@b.example",
            "given_name": "A",
            "family_name": "B",
            "org_name": "Acme",
            "accept_terms": True,
            "accept_privacy": False,
            "terms_version": "1",
        },
    )
    assert resp.status_code == 422


async def test_a_sign_up_is_accepted_and_logged(
    api_client, monkeypatch, sqlite_session_factory, settings, stable_key
):
    async def fake_sign_up(settings, **kwargs):
        return signup.SignupResult(kind="org", user_id="u-9", org_id="org-9")

    monkeypatch.setattr(signup, "sign_up", fake_sign_up)
    monkeypatch.setattr(signup_router, "get_settings", lambda: settings)
    resp = await api_client.post(
        "/v1/signup",
        json={
            "kind": "org",
            "email": "a@b.example",
            "given_name": "A",
            "family_name": "B",
            "org_name": "Acme",
            "accept_terms": True,
            "accept_privacy": True,
            "terms_version": "3",
            "proof": await solved_proof(api_client),
        },
    )
    assert resp.status_code == 202
    assert resp.json() == {"status": "check_email"}

    from sqlalchemy import select

    from app.api.models import SignupAttempt
    from app.security.models import AuditEvent

    async with sqlite_session_factory() as session:
        events = (await session.scalars(select(AuditEvent))).all()
        attempts = (await session.scalars(select(SignupAttempt))).all()
    signed = [e for e in events if e.action == "signup.org"]
    assert len(signed) == 1
    assert signed[0].org_id == "org-9" and signed[0].actor_id == "u-9"
    # The attempt is kept for the limits and the cleanup, without the address.
    assert [(a.outcome, a.user_id, a.org_id) for a in attempts] == [("created", "u-9", "org-9")]
    assert attempts[0].domain == "b.example" and "a@b" not in attempts[0].email_hash


async def solved_proof(api_client) -> dict:
    """What the sign-up page does before it sends the form."""
    from app.api import signup_guard

    resp = await api_client.get("/v1/signup/challenge")
    assert resp.status_code == 200, resp.text
    made = signup_guard.Challenge(**resp.json())
    return {**resp.json(), "number": signup_guard.solve(made)}


def test_router_is_registered():
    assert signup_router.router.prefix == "/v1/signup"
