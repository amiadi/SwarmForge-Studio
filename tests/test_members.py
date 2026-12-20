"""Org member management (`/v1/members`, app/api/zitadel_members.py),
against an in-memory fake of the parts of Zitadel's API it calls.
"""

import json

import httpx
import pytest

from app.api.config import Settings
from app.api.routers import members as members_router
from app.api.zitadel_members import ZitadelMembers, is_configured

ORG = "org-test"
OTHER_ORG = "org-other"
PROJECT = "proj-1"


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


class FakeZitadel:
    """Users, user grants and one project, with the request shapes the
    client sends. Records every request for assertions."""

    def __init__(self, *, owned_by: str = ORG) -> None:
        self.users: dict[str, dict] = {}
        self.grants: dict[str, dict] = {}
        self.requests: list[httpx.Request] = []
        self.owned_by = owned_by
        self.invites_sent: list[str] = []
        self.send_code_bodies: list[dict] = []
        self._n = 0
        self.add_user("user-test", "admin@example.com", ORG, role="admin")

    def _id(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}-{self._n}"

    def add_user(self, user_id: str, email: str, org: str, role: str | None = None) -> None:
        self.users[user_id] = {"userId": user_id, "email": email, "org": org}
        if role:
            gid = self._id("grant")
            self.grants[gid] = {
                "id": gid,
                "userId": user_id,
                "projectId": PROJECT,
                "roleKeys": [role],
                "org": org,
                "state": "USER_GRANT_STATE_ACTIVE",
            }

    def _grant_view(self, g: dict) -> dict:
        user = self.users[g["userId"]]
        return {
            "id": g["id"],
            "userId": g["userId"],
            "projectId": g["projectId"],
            "roleKeys": g["roleKeys"],
            "email": user["email"],
            "userName": user["email"],
            "displayName": user["email"].split("@")[0],
            "state": g["state"],
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("authorization") != "Bearer test-pat":
            return httpx.Response(401, json={"message": "no token"})
        org = request.headers.get("x-zitadel-orgid")
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else {}

        if path == "/management/v1/projects/_search":
            if org == self.owned_by:
                return httpx.Response(
                    200, json={"result": [{"id": PROJECT, "name": "SwarmForge Studio API"}]}
                )
            return httpx.Response(200, json={"result": []})
        if path == "/management/v1/granted_projects/_search":
            if org != self.owned_by:
                return httpx.Response(
                    200,
                    json={
                        "result": [
                            {
                                "projectId": PROJECT,
                                "projectName": "SwarmForge Studio API",
                                "grantId": "pg-1",
                            }
                        ]
                    },
                )
            return httpx.Response(200, json={"result": []})
        if path == "/management/v1/users/grants/_search":
            mine = [self._grant_view(g) for g in self.grants.values() if g["org"] == org]
            return httpx.Response(200, json={"result": mine})
        if path == "/v2/users" and method == "POST":
            email = body["queries"][0]["emailQuery"]["emailAddress"].lower()
            found = [
                {"userId": u["userId"], "details": {"resourceOwner": u["org"]}}
                for u in self.users.values()
                if u["email"].lower() == email
            ]
            return httpx.Response(200, json={"result": found})
        if path == "/v2/users/human":
            user_id = self._id("user")
            self.users[user_id] = {
                "userId": user_id,
                "email": body["email"]["email"],
                "org": body["organization"]["orgId"],
            }
            return httpx.Response(201, json={"userId": user_id})
        if path.startswith("/v2/users/") and path.endswith("/invite_code"):
            user_id = path.split("/")[3]
            if "returnCode" in body:
                return httpx.Response(200, json={"inviteCode": "CODE123"})
            self.invites_sent.append(user_id)
            self.send_code_bodies.append(body["sendCode"])
            return httpx.Response(200, json={})
        if path.startswith("/v2/users/") and method == "GET":
            user = self.users.get(path.split("/")[3])
            if user is None:
                return httpx.Response(404, json={"message": "user not found"})
            return httpx.Response(
                200,
                json={
                    "user": {
                        "details": {"resourceOwner": user["org"]},
                        "state": user.get("state", "USER_STATE_ACTIVE"),
                    }
                },
            )
        if path.startswith("/v2/users/") and method == "DELETE":
            user_id = path.split("/")[3]
            if self.users[user_id]["org"] != org and org is not None:
                return httpx.Response(403, json={"message": "wrong org"})
            del self.users[user_id]
            return httpx.Response(200, json={})
        if path == "/management/v1/users/_search":
            assert body["queries"] == [{"typeQuery": {"type": "TYPE_HUMAN"}}]
            mine = [
                {
                    "id": u["userId"],
                    "state": "USER_STATE_ACTIVE",
                    "userName": u["email"],
                    "details": {"resourceOwner": u["org"]},
                    "human": {"email": {"email": u["email"]}, "profile": {"displayName": "D"}},
                }
                for u in self.users.values()
                if u["org"] == org
            ]
            return httpx.Response(200, json={"result": mine})
        if path.startswith("/management/v1/users/") and "/grants" in path:
            parts = path.split("/")
            user_id = parts[4]
            if method == "POST":
                if self.users[user_id]["org"] != org and "projectGrantId" not in body:
                    return httpx.Response(400, json={"message": "user not in org"})
                gid = self._id("grant")
                self.grants[gid] = {
                    "id": gid,
                    "userId": user_id,
                    "projectId": body["projectId"],
                    "projectGrantId": body.get("projectGrantId"),
                    "roleKeys": body["roleKeys"],
                    "org": org,
                    "state": "USER_GRANT_STATE_ACTIVE",
                }
                return httpx.Response(200, json={"userGrantId": gid})
            gid = parts[6]
            grant = self.grants.get(gid)
            if grant is None or grant["org"] != org:
                return httpx.Response(404, json={"message": "grant not found"})
            if method == "PUT":
                grant["roleKeys"] = body["roleKeys"]
                return httpx.Response(200, json={})
            if method == "DELETE":
                del self.grants[gid]
                return httpx.Response(200, json={})
        return httpx.Response(404, json={"message": f"unexpected {method} {path}"})

    def roles_of(self, user_id: str) -> list[str]:
        return [r for g in self.grants.values() if g["userId"] == user_id for r in g["roleKeys"]]


@pytest.fixture
def pat_file(tmp_path):
    path = tmp_path / "zitadel.pat"
    path.write_text("test-pat\n")
    return str(path)


@pytest.fixture
def zitadel(monkeypatch, pat_file):
    fake = FakeZitadel()
    settings = Settings(
        zitadel_api_token_path=pat_file,
        zitadel_api_url="http://zitadel:8080",
        zitadel_issuer="https://auth.example.com",
    )

    def _client(org_id: str) -> ZitadelMembers:
        return ZitadelMembers(settings, org_id, transport=httpx.MockTransport(fake.handler))

    monkeypatch.setattr(members_router, "members_client", _client)
    fake.settings = settings
    return fake


async def _audit(api_client, action: str) -> list[dict]:
    return (await api_client.get(f"/v1/audit/events?action={action}")).json()


# --- listing --------------------------------------------------------------------


async def test_list_shows_this_orgs_members_with_roles(api_client, zitadel):
    zitadel.add_user("u-ed", "ed@example.com", ORG, role="editor")
    zitadel.add_user("u-out", "out@example.com", OTHER_ORG, role="admin")
    resp = await api_client.get("/v1/members")
    assert resp.status_code == 200
    rows = {m["email"]: m for m in resp.json()}
    assert set(rows) == {"admin@example.com", "ed@example.com"}
    assert rows["admin@example.com"]["role"] == "admin"
    assert rows["admin@example.com"]["is_you"] is True
    assert rows["ed@example.com"]["role"] == "editor"
    # Every call goes to the caller's own org, with the service token,
    # and with the issuer's host so Zitadel finds the instance.
    for request in zitadel.requests:
        assert request.headers["authorization"] == "Bearer test-pat"
        assert request.headers["host"] == "auth.example.com"


async def test_only_admins_manage_members(api_client, make_token, zitadel):
    editor = _auth(make_token(roles=("editor",), user_id="u-ed"))
    assert (await api_client.get("/v1/members", headers=editor)).status_code == 403
    resp = await api_client.post(
        "/v1/members/invitations", json={"email": "x@example.com"}, headers=editor
    )
    assert resp.status_code == 403
    assert zitadel.users.keys() == {"user-test"}


async def test_personal_users_have_no_members(api_client, make_token, zitadel):
    personal = _auth(make_token(org_id=None, roles=(), user_id="solo"))
    resp = await api_client.get("/v1/members", headers=personal)
    assert resp.status_code == 409
    assert zitadel.requests == []


async def test_without_a_zitadel_credential_it_is_a_clear_501(api_client):
    assert not is_configured(Settings())
    resp = await api_client.get("/v1/members")
    assert resp.status_code == 501
    assert "Zitadel's console" in resp.json()["detail"]


# --- inviting ---------------------------------------------------------------------


async def test_invite_new_person_creates_user_in_this_org_with_role_and_emails_invite(
    api_client, zitadel
):
    resp = await api_client.post(
        "/v1/members/invitations",
        json={"email": "new@example.com", "role": "editor", "given_name": "Noa"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["created"] is True and body["role"] == "editor"
    assert body["invite_link"] is None
    user_id = body["user_id"]
    assert zitadel.users[user_id]["org"] == ORG
    assert zitadel.roles_of(user_id) == ["editor"]
    assert zitadel.invites_sent == [user_id]

    listed = {m["email"]: m["role"] for m in (await api_client.get("/v1/members")).json()}
    assert listed["new@example.com"] == "editor"

    events = await _audit(api_client, "member.invite")
    assert events[0]["outcome"] == "success"
    assert events[0]["details"]["role"] == "editor"
    assert events[0]["details"]["new_user"] is True


async def test_invite_in_link_mode_returns_a_link_and_sends_no_mail(
    api_client, zitadel, monkeypatch
):
    settings = zitadel.settings.model_copy(update={"member_invites": "link"})
    monkeypatch.setattr(
        members_router,
        "members_client",
        lambda org: ZitadelMembers(settings, org, transport=httpx.MockTransport(zitadel.handler)),
    )
    resp = await api_client.post("/v1/members/invitations", json={"email": "l@example.com"})
    assert resp.status_code == 201
    link = resp.json()["invite_link"]
    assert link.startswith("https://auth.example.com/ui/v2/login/verify?")
    assert "code=CODE123" in link and f"orgId={ORG}" in link and "invite=true" in link
    assert zitadel.invites_sent == []


async def test_emailed_invite_uses_zitadels_own_page_unless_an_invite_url_is_set(
    api_client, zitadel, monkeypatch
):
    resp = await api_client.post("/v1/members/invitations", json={"email": "a@example.com"})
    assert resp.status_code == 201
    assert zitadel.send_code_bodies[-1] == {"applicationName": "SwarmForge Studio"}

    settings = zitadel.settings.model_copy(
        update={"zitadel_invite_url": "https://app.example.com/invite"}
    )
    monkeypatch.setattr(
        members_router,
        "members_client",
        lambda org: ZitadelMembers(settings, org, transport=httpx.MockTransport(zitadel.handler)),
    )
    resp = await api_client.post("/v1/members/invitations", json={"email": "b@example.com"})
    assert resp.status_code == 201
    assert resp.json()["invite_link"] is None
    assert zitadel.send_code_bodies[-1]["urlTemplate"] == (
        "https://app.example.com/invite?"
        "userId={{.UserID}}&code={{.Code}}&orgId={{.OrgID}}&invite=true"
    )


async def test_invites_open_zitadels_invite_page_on_the_public_address(
    api_client, zitadel, monkeypatch
):
    """The dev stack's issuer is localhost; SWARMFORGE_ZITADEL_PUBLIC_URL
    makes the links open on the address people's browsers use."""
    public = zitadel.settings.model_copy(update={"zitadel_public_url": "http://192.168.1.50:8081/"})

    def use(settings):
        monkeypatch.setattr(
            members_router,
            "members_client",
            lambda org: ZitadelMembers(
                settings, org, transport=httpx.MockTransport(zitadel.handler)
            ),
        )

    use(public)
    resp = await api_client.post("/v1/members/invitations", json={"email": "c@example.com"})
    assert resp.status_code == 201
    assert zitadel.send_code_bodies[-1]["urlTemplate"] == (
        "http://192.168.1.50:8081/ui/login/user/invite?"
        "userID={{.UserID}}&code={{.Code}}&orgID={{.OrgID}}"
    )

    use(public.model_copy(update={"member_invites": "link"}))
    resp = await api_client.post("/v1/members/invitations", json={"email": "d@example.com"})
    link = resp.json()["invite_link"]
    assert link.startswith("http://192.168.1.50:8081/ui/login/user/invite?userID=")
    assert "code=CODE123" in link and f"orgID={ORG}" in link


async def test_inviting_an_existing_user_of_this_org_just_grants_access(api_client, zitadel):
    zitadel.add_user("u-known", "known@example.com", ORG)
    resp = await api_client.post(
        "/v1/members/invitations", json={"email": "KNOWN@example.com", "role": "viewer"}
    )
    assert resp.status_code == 201
    assert resp.json()["created"] is False
    assert zitadel.roles_of("u-known") == ["viewer"]
    assert zitadel.invites_sent == []


async def test_a_user_of_another_org_is_never_added_or_touched(api_client, zitadel):
    zitadel.add_user("u-out", "out@example.com", OTHER_ORG)
    resp = await api_client.post("/v1/members/invitations", json={"email": "out@example.com"})
    assert resp.status_code == 409
    assert "another organization" in resp.json()["detail"]
    assert zitadel.roles_of("u-out") == []
    events = await _audit(api_client, "member.invite")
    assert events[0]["outcome"] == "denied"


async def test_inviting_an_existing_member_is_409(api_client, zitadel):
    resp = await api_client.post("/v1/members/invitations", json={"email": "admin@example.com"})
    assert resp.status_code == 409


@pytest.mark.parametrize(
    "payload",
    [{"email": "not-an-email"}, {"email": "a@example.com", "role": "owner"}],
)
async def test_invite_validates_email_and_role(api_client, zitadel, payload):
    assert (await api_client.post("/v1/members/invitations", json=payload)).status_code == 422


async def test_project_granted_to_the_org_uses_the_project_grant(api_client, make_token, zitadel):
    zitadel.owned_by = "org-owner"
    resp = await api_client.post("/v1/members/invitations", json={"email": "g@example.com"})
    assert resp.status_code == 201
    grant_posts = [
        json.loads(r.content)
        for r in zitadel.requests
        if r.method == "POST" and r.url.path.endswith("/grants")
    ]
    assert grant_posts[0]["projectGrantId"] == "pg-1"


async def test_people_without_a_role_are_listed_and_can_be_given_one(api_client, zitadel):
    # Their org's own directory created them on their first sign-in.
    zitadel.add_user("u-new", "new@example.com", ORG)
    zitadel.add_user("u-out", "out@example.com", OTHER_ORG)
    waiting = (await api_client.get("/v1/members/without-access")).json()
    assert [(p["user_id"], p["role"], p["email"]) for p in waiting] == [
        ("u-new", "none", "new@example.com")
    ]
    assert "u-new" not in [m["user_id"] for m in (await api_client.get("/v1/members")).json()]

    resp = await api_client.post("/v1/members/without-access/u-new", json={"role": "editor"})
    assert resp.status_code == 201
    assert resp.json()["role"] == "editor"
    assert zitadel.roles_of("u-new") == ["editor"]
    assert (await api_client.get("/v1/members/without-access")).json() == []
    events = await _audit(api_client, "member.give_access")
    assert events[0]["details"]["role"] == "editor"


async def test_only_people_of_this_org_without_a_role_can_be_given_one(api_client, zitadel):
    zitadel.add_user("u-out", "out@example.com", OTHER_ORG)
    zitadel.add_user("u-v", "v@example.com", ORG, role="viewer")
    for user_id in ("u-out", "u-v", "nobody"):
        resp = await api_client.post(
            f"/v1/members/without-access/{user_id}", json={"role": "admin"}
        )
        assert resp.status_code == 404
    assert zitadel.roles_of("u-out") == []
    assert zitadel.roles_of("u-v") == ["viewer"]


async def test_giving_a_role_needs_an_admin(api_client, make_token, zitadel):
    zitadel.add_user("u-new", "new@example.com", ORG)
    token = make_token(roles=["editor"])
    resp = await api_client.post(
        "/v1/members/without-access/u-new", json={"role": "admin"}, headers=_auth(token)
    )
    assert resp.status_code == 403
    assert zitadel.roles_of("u-new") == []


# --- changing role and removing --------------------------------------------------------


async def test_change_role_is_applied_in_zitadel_and_audited(api_client, zitadel):
    zitadel.add_user("u-v", "v@example.com", ORG, role="viewer")
    resp = await api_client.patch("/v1/members/u-v", json={"role": "admin"})
    assert resp.status_code == 200
    assert resp.json()["role"] == "admin"
    assert zitadel.roles_of("u-v") == ["admin"]
    event = (await _audit(api_client, "member.role_change"))[0]
    assert event["details"]["from"] == "viewer" and event["details"]["to"] == "admin"


async def test_the_last_admin_cant_be_demoted_or_removed(api_client, zitadel):
    resp = await api_client.patch("/v1/members/user-test", json={"role": "viewer"})
    assert resp.status_code == 409
    assert (await api_client.delete("/v1/members/user-test")).status_code == 409
    assert zitadel.roles_of("user-test") == ["admin"]
    # With a second admin, the first can step down.
    zitadel.add_user("u-a2", "a2@example.com", ORG, role="admin")
    assert (
        await api_client.patch("/v1/members/user-test", json={"role": "editor"})
    ).status_code == 200


async def test_remove_takes_away_access_but_keeps_the_user(api_client, zitadel):
    zitadel.add_user("u-v", "v@example.com", ORG, role="viewer")
    assert (await api_client.delete("/v1/members/u-v")).status_code == 204
    assert zitadel.roles_of("u-v") == []
    assert "u-v" in zitadel.users
    event = (await _audit(api_client, "member.remove"))[0]
    assert event["details"]["role"] == "viewer"


async def test_remove_with_delete_user_deletes_a_user_of_this_org(api_client, zitadel):
    zitadel.add_user("u-v", "v@example.com", ORG, role="viewer")
    resp = await api_client.delete("/v1/members/u-v?delete_user=true")
    assert resp.status_code == 204
    assert "u-v" not in zitadel.users


async def test_members_of_another_org_cant_be_changed_or_removed(api_client, zitadel):
    zitadel.add_user("u-out", "out@example.com", OTHER_ORG, role="viewer")
    assert (await api_client.patch("/v1/members/u-out", json={"role": "admin"})).status_code == 404
    assert (await api_client.delete("/v1/members/u-out")).status_code == 404
    assert zitadel.roles_of("u-out") == ["viewer"]
    events = await _audit(api_client, "member.role_change")
    assert events[0]["outcome"] == "denied"


async def test_resend_invitation(api_client, zitadel):
    zitadel.add_user("u-v", "v@example.com", ORG, role="viewer")
    resp = await api_client.post("/v1/members/u-v/invitation")
    assert resp.status_code == 200
    assert zitadel.invites_sent == ["u-v"]
    assert (await api_client.post("/v1/members/nobody/invitation")).status_code == 404


async def test_zitadel_refusing_the_service_account_is_a_502_without_the_token(
    api_client, zitadel, tmp_path, monkeypatch
):
    bad = tmp_path / "bad.pat"
    bad.write_text("wrong")
    settings = zitadel.settings.model_copy(update={"zitadel_api_token_path": str(bad)})
    monkeypatch.setattr(
        members_router,
        "members_client",
        lambda org: ZitadelMembers(settings, org, transport=httpx.MockTransport(zitadel.handler)),
    )
    resp = await api_client.post("/v1/members/invitations", json={"email": "z@example.com"})
    assert resp.status_code == 502
    assert "wrong" not in resp.text and "test-pat" not in resp.text


# --- handing over the admin role ---------------------------------------------------


async def test_handover_makes_them_admin_and_the_caller_steps_down(api_client, zitadel):
    zitadel.add_user("u-ed", "ed@example.com", ORG, role="editor")
    resp = await api_client.post("/v1/members/u-ed/handover", json={"your_role": "viewer"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["new_admin"]["role"] == "admin" and body["new_admin"]["email"] == "ed@example.com"
    assert body["you"]["role"] == "viewer" and body["you"]["is_you"] is True
    assert zitadel.roles_of("u-ed") == ["admin"]
    assert zitadel.roles_of("user-test") == ["viewer"]
    event = (await _audit(api_client, "member.handover"))[0]
    assert event["outcome"] == "success"
    assert event["details"]["their_previous_role"] == "editor"
    assert event["details"]["your_role"] == "viewer"


async def test_handover_keeps_editor_by_default(api_client, zitadel):
    zitadel.add_user("u-v", "v@example.com", ORG, role="viewer")
    resp = await api_client.post("/v1/members/u-v/handover", json={})
    assert resp.status_code == 200
    assert zitadel.roles_of("user-test") == ["editor"]


async def test_handover_to_yourself_or_a_stranger_changes_nothing(api_client, zitadel):
    resp = await api_client.post("/v1/members/user-test/handover", json={})
    assert resp.status_code == 409
    zitadel.add_user("u-out", "out@example.com", OTHER_ORG, role="viewer")
    assert (await api_client.post("/v1/members/u-out/handover", json={})).status_code == 404
    assert zitadel.roles_of("user-test") == ["admin"]
    assert zitadel.roles_of("u-out") == ["viewer"]
    events = await _audit(api_client, "member.handover")
    assert {e["outcome"] for e in events} == {"denied"}


async def test_handover_is_for_admins_and_cant_make_you_admin_again(
    api_client, make_token, zitadel
):
    zitadel.add_user("u-v", "v@example.com", ORG, role="viewer")
    editor = _auth(make_token(roles=("editor",), user_id="u-ed"))
    resp = await api_client.post("/v1/members/u-v/handover", json={}, headers=editor)
    assert resp.status_code == 403
    resp = await api_client.post("/v1/members/u-v/handover", json={"your_role": "admin"})
    assert resp.status_code == 422
    assert zitadel.roles_of("u-v") == ["viewer"]


# --- system administrators ---------------------------------------------------------


def _make_system_admin(zitadel: FakeZitadel, user_id: str) -> None:
    for grant in zitadel.grants.values():
        if grant["userId"] == user_id:
            grant["roleKeys"].append("system_admin")


async def test_members_list_marks_system_admins(api_client, zitadel):
    zitadel.add_user("u-sys", "sys@example.com", ORG, role="admin")
    _make_system_admin(zitadel, "u-sys")
    rows = {m["email"]: m for m in (await api_client.get("/v1/members")).json()}
    assert rows["sys@example.com"]["system_admin"] is True
    assert rows["sys@example.com"]["role"] == "admin"
    assert rows["admin@example.com"]["system_admin"] is False


async def test_an_org_admin_cant_change_or_remove_a_system_admin(api_client, zitadel):
    zitadel.add_user("u-sys", "sys@example.com", ORG, role="admin")
    _make_system_admin(zitadel, "u-sys")
    resp = await api_client.patch("/v1/members/u-sys", json={"role": "viewer"})
    assert resp.status_code == 403
    assert "system" in resp.json()["detail"]
    assert (await api_client.delete("/v1/members/u-sys")).status_code == 403
    assert sorted(zitadel.roles_of("u-sys")) == ["admin", "system_admin"]


async def test_a_system_admin_keeps_that_role_when_their_org_role_changes(
    api_client, make_token, zitadel
):
    zitadel.add_user("u-sys", "sys@example.com", ORG, role="admin")
    _make_system_admin(zitadel, "u-sys")
    sysadmin = _auth(make_token(roles=("admin", "system_admin"), user_id="user-test"))
    resp = await api_client.patch(
        "/v1/members/u-sys", json={"role": "editor"}, headers=sysadmin
    )
    assert resp.status_code == 200
    assert sorted(zitadel.roles_of("u-sys")) == ["editor", "system_admin"]
    resp = await api_client.delete("/v1/members/u-sys", headers=sysadmin)
    assert resp.status_code == 204
    assert zitadel.roles_of("u-sys") == []


async def test_me_says_whether_the_caller_is_a_system_admin(api_client, make_token):
    me = (await api_client.get("/v1/me")).json()
    assert me["system_admin"] is False
    sysadmin = _auth(make_token(roles=("admin", "system_admin")))
    me = (await api_client.get("/v1/me", headers=sysadmin)).json()
    assert me["system_admin"] is True
    assert "system_admin" not in me["roles"]
