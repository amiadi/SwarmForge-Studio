"""Personal API keys (`/v1/api-keys`, app/api/api_keys.py) and signing
in with one (app/api/auth.py)."""

from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from app.api import api_key_owners, api_keys
from app.api.config import Settings
from app.api.models import ApiKey
from app.api.routers import members as members_router
from app.api.zitadel_members import ZitadelMembers
from app.security.models import AuditEvent
from tests.test_members import ORG, FakeZitadel


@pytest.fixture
def zitadel(monkeypatch, tmp_path):
    """The member routes against tests/test_members.py's fake Zitadel."""
    pat = tmp_path / "zitadel.pat"
    pat.write_text("test-pat\n")
    fake = FakeZitadel()
    settings = Settings(
        zitadel_api_token_path=str(pat),
        zitadel_api_url="http://zitadel:8080",
        zitadel_issuer="https://auth.example.com",
    )
    monkeypatch.setattr(
        members_router,
        "members_client",
        lambda org: ZitadelMembers(settings, org, transport=httpx.MockTransport(fake.handler)),
    )
    return fake


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def _make(api_client, headers=None, **payload) -> dict:
    body = {"name": "ci script", **payload}
    resp = await api_client.post("/v1/api-keys", json=body, headers=headers or {})
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _events(factory, action: str) -> list[AuditEvent]:
    async with factory() as session:
        return list(
            (await session.scalars(select(AuditEvent).where(AuditEvent.action == action))).all()
        )


# --- making and listing -------------------------------------------------------------


async def test_create_returns_the_key_once_and_stores_only_its_hash(
    api_client, sqlite_session_factory
):
    created = await _make(api_client, role="editor", expires_in_days=30)
    key = created["key"]
    assert key.startswith(f"sfk_{created['prefix']}_")
    assert len(created["prefix"]) == 8
    assert created["role"] == "editor" and created["active"] is True
    assert created["user_id"] == "user-test" and created["org_id"] == ORG

    listed = (await api_client.get("/v1/api-keys")).json()
    assert [k["prefix"] for k in listed] == [created["prefix"]]
    assert "key" not in listed[0]

    async with sqlite_session_factory() as session:
        row = await session.get(ApiKey, created["id"])
        assert row.key_hash == api_keys.hash_key(key)
        assert key not in str(vars(row))
        expires = api_keys._aware(row.expires_at)
        made = api_keys._aware(row.created_at)
        assert expires - made == timedelta(days=30)
    events = await _events(sqlite_session_factory, "api_key.create")
    assert events[0].details["prefix"] == created["prefix"]
    assert events[0].details["role"] == "editor"
    assert key not in str(events[0].details)


async def test_defaults_and_limits(api_client):
    created = await _make(api_client)
    assert created["role"] == "viewer"
    for bad in ({"expires_in_days": 0}, {"expires_in_days": 366}, {"name": "  "}, {"role": "x"}):
        resp = await api_client.post("/v1/api-keys", json={"name": "k", **bad})
        assert resp.status_code == 422, bad


async def test_role_is_capped_at_the_creators_role(api_client, make_token):
    editor = _auth(make_token(roles=("editor",), user_id="u-ed"))
    resp = await api_client.post(
        "/v1/api-keys", json={"name": "too high", "role": "admin"}, headers=editor
    )
    assert resp.status_code == 403
    assert (await _make(api_client, headers=editor, role="editor"))["role"] == "editor"
    assert (await _make(api_client, headers=editor, role="viewer"))["role"] == "viewer"


async def test_at_most_twenty_active_keys(api_client, monkeypatch):
    monkeypatch.setattr(api_keys, "MAX_ACTIVE_PER_USER", 2)
    first = await _make(api_client)
    await _make(api_client)
    assert (await api_client.post("/v1/api-keys", json={"name": "3"})).status_code == 409
    assert (await api_client.delete(f"/v1/api-keys/{first['id']}")).status_code == 204
    await _make(api_client)


# --- signing in with a key ---------------------------------------------------------


async def test_a_key_acts_as_its_owner_with_its_role(api_client):
    key = (await _make(api_client, role="viewer"))["key"]
    me = await api_client.get("/v1/me", headers=_auth(key))
    assert me.status_code == 200
    assert me.json() == {
        "user_id": "user-test",
        "org_id": ORG,
        "roles": ["viewer"],
        "system_admin": False,
    }
    # A viewer key can read swarms but not make one, though its owner is admin.
    assert (await api_client.get("/v1/swarms", headers=_auth(key))).status_code == 200
    resp = await api_client.post(
        "/v1/swarms",
        json={"name": "s", "agents": [{"name": "a", "model": "m", "system_prompt": "p"}]},
        headers=_auth(key),
    )
    assert resp.status_code == 403


async def test_editor_key_can_make_a_swarm(api_client):
    key = (await _make(api_client, role="editor"))["key"]
    resp = await api_client.post(
        "/v1/swarms",
        json={"name": "s", "agents": [{"name": "a", "model": "m", "system_prompt": "p"}]},
        headers=_auth(key),
    )
    assert resp.status_code == 201


async def test_bad_keys_all_get_the_same_401(api_client, sqlite_session_factory):
    good = await _make(api_client)
    key = good["key"]
    wrong_secret = key[:-4] + ("aaaa" if not key.endswith("aaaa") else "bbbb")
    unknown_prefix = "sfk_00000000_" + key.split("_", 2)[2]
    malformed = "sfk_nonsense"
    for bad in (wrong_secret, unknown_prefix, malformed):
        resp = await api_client.get("/v1/me", headers=_auth(bad))
        assert resp.status_code == 401
        assert resp.json()["detail"] == "invalid API key"

    async with sqlite_session_factory() as session:
        row = await session.get(ApiKey, good["id"])
        row.expires_at = api_keys.now() - timedelta(seconds=1)
        await session.commit()
    expired = await api_client.get("/v1/me", headers=_auth(key))
    assert expired.status_code == 401 and expired.json()["detail"] == "invalid API key"


async def test_revoked_key_gets_401(api_client):
    created = await _make(api_client)
    assert (await api_client.get("/v1/me", headers=_auth(created["key"]))).status_code == 200
    assert (await api_client.delete(f"/v1/api-keys/{created['id']}")).status_code == 204
    resp = await api_client.get("/v1/me", headers=_auth(created["key"]))
    assert resp.status_code == 401
    listed = (await api_client.get("/v1/api-keys")).json()
    assert listed[0]["revoked_at"] is not None and listed[0]["active"] is False


async def test_a_key_stays_in_its_own_scope(api_client):
    key = (await _make(api_client))["key"]
    resp = await api_client.get("/v1/me", headers={**_auth(key), "X-SwarmForge-Org": "org-other"})
    assert resp.status_code == 403
    same = await api_client.get("/v1/me", headers={**_auth(key), "X-SwarmForge-Org": ORG})
    assert same.status_code == 200


async def test_last_used_is_written_at_most_once_a_minute(
    api_client, sqlite_session_factory, monkeypatch
):
    created = await _make(api_client)
    start = api_keys.now()
    clock = {"now": start}
    monkeypatch.setattr(api_keys, "now", lambda: clock["now"])

    async def last_used():
        async with sqlite_session_factory() as session:
            row = await session.get(ApiKey, created["id"])
            return api_keys._aware(row.last_used_at)

    await api_client.get("/v1/me", headers=_auth(created["key"]))
    assert await last_used() == start
    clock["now"] = start + timedelta(seconds=30)
    await api_client.get("/v1/me", headers=_auth(created["key"]))
    assert await last_used() == start
    clock["now"] = start + timedelta(seconds=61)
    await api_client.get("/v1/me", headers=_auth(created["key"]))
    assert await last_used() == start + timedelta(seconds=61)


# --- what a key can't do -------------------------------------------------------------


async def test_a_key_cant_manage_keys(api_client, sqlite_session_factory):
    created = await _make(api_client, role="admin")
    headers = _auth(created["key"])
    assert (
        await api_client.post("/v1/api-keys", json={"name": "x"}, headers=headers)
    ).status_code == 403
    deleted = await api_client.delete(f"/v1/api-keys/{created['id']}", headers=headers)
    assert deleted.status_code == 403
    assert (await api_client.get("/v1/api-keys?all=true", headers=headers)).status_code == 403
    # Its owner's own list is fine (no secrets in it).
    own = await api_client.get("/v1/api-keys", headers=headers)
    assert own.status_code == 200 and own.json()[0]["active"] is True
    denied = await _events(sqlite_session_factory, "authz.denied")
    assert denied and denied[0].details["via_key"] == created["id"]


async def test_a_key_is_never_a_system_admin(api_client, make_token):
    sysadmin = _auth(make_token(roles=("admin", "system_admin")))
    assert (await api_client.get("/v1/me", headers=sysadmin)).json()["system_admin"] is True
    key = (await _make(api_client, headers=sysadmin, role="admin"))["key"]
    assert (await api_client.get("/v1/me", headers=_auth(key))).json()["system_admin"] is False
    for path in ("/v1/admin/overview", "/v1/admin/system-admins", "/v1/deployment/settings"):
        assert (await api_client.get(path, headers=_auth(key))).status_code == 403, path


async def test_a_key_cant_change_members_or_the_account(api_client, zitadel):
    zitadel.add_user("u-v", "v@example.com", ORG, role="viewer")
    key = (await _make(api_client, role="admin"))["key"]
    headers = _auth(key)
    # An admin key may read the member list...
    assert (await api_client.get("/v1/members", headers=headers)).status_code == 200
    # ...but changes nothing.
    calls = [
        api_client.patch("/v1/members/u-v", json={"role": "admin"}, headers=headers),
        api_client.delete("/v1/members/u-v", headers=headers),
        api_client.post(
            "/v1/members/invitations", json={"email": "n@example.com"}, headers=headers
        ),
        api_client.post("/v1/members/u-v/handover", json={"your_role": "editor"}, headers=headers),
        api_client.post("/v1/members/u-v/invitation", headers=headers),
        api_client.get("/v1/me/account", headers=headers),
        api_client.post(
            "/v1/me/account/password",
            json={"current_password": "a", "new_password": "b" * 12},
            headers=headers,
        ),
    ]
    for call in calls:
        assert (await call).status_code == 403
    assert zitadel.roles_of("u-v") == ["viewer"]


# --- org admins and scope ---------------------------------------------------------


async def test_org_admin_sees_and_revokes_every_key_in_the_org(
    api_client, make_token, sqlite_session_factory
):
    editor = _auth(make_token(roles=("editor",), user_id="u-ed"))
    theirs = await _make(api_client, headers=editor, role="editor")
    mine = await _make(api_client)

    assert [k["id"] for k in (await api_client.get("/v1/api-keys")).json()] == [mine["id"]]
    every = (await api_client.get("/v1/api-keys?all=true")).json()
    assert {(k["id"], k["user_id"]) for k in every} == {
        (theirs["id"], "u-ed"),
        (mine["id"], "user-test"),
    }
    # The editor can't list everyone's, nor revoke the admin's key.
    assert (await api_client.get("/v1/api-keys?all=true", headers=editor)).status_code == 403
    assert (
        await api_client.delete(f"/v1/api-keys/{mine['id']}", headers=editor)
    ).status_code == 404

    assert (await api_client.delete(f"/v1/api-keys/{theirs['id']}")).status_code == 204
    assert (await api_client.get("/v1/me", headers=_auth(theirs["key"]))).status_code == 401
    event = (await _events(sqlite_session_factory, "api_key.revoke"))[0]
    assert event.details["owner"] == "u-ed" and event.details["reason"] == "by org admin"


async def test_keys_dont_cross_orgs(api_client, make_token):
    other_admin = _auth(make_token(org_id="org-other", roles=("admin",), user_id="u-o"))
    mine = await _make(api_client)
    assert (await api_client.get("/v1/api-keys?all=true", headers=other_admin)).json() == []
    resp = await api_client.delete(f"/v1/api-keys/{mine['id']}", headers=other_admin)
    assert resp.status_code == 404
    assert (await api_client.get("/v1/me", headers=_auth(mine["key"]))).status_code == 200


async def test_personal_space_keys(api_client, make_token):
    solo = _auth(make_token(org_id=None, roles=(), user_id="solo"))
    created = await _make(api_client, headers=solo, role="viewer")
    assert created["org_id"] == "personal:solo"
    key = _auth(created["key"])
    me = (await api_client.get("/v1/me", headers=key)).json()
    assert me["org_id"] == "personal:solo" and me["roles"] == ["viewer"]
    personal = await api_client.get("/v1/me", headers={**key, "X-SwarmForge-Org": "personal"})
    assert personal.status_code == 200
    # In a personal space the owner manages everything, but a viewer key doesn't.
    resp = await api_client.post(
        "/v1/model-credentials",
        json={"name": "v", "kind": "local", "provider": "vllm", "api_base": "http://v:8010/v1"},
        headers=key,
    )
    assert resp.status_code == 403
    admin_key = _auth((await _make(api_client, headers=solo, role="admin"))["key"])
    resp = await api_client.post(
        "/v1/model-credentials",
        json={"name": "v", "kind": "local", "provider": "vllm", "api_base": "http://v:8010/v1"},
        headers=admin_key,
    )
    assert resp.status_code == 201


# --- member changes revoke keys -------------------------------------------------------


async def test_lowering_a_role_revokes_keys_above_it(
    api_client,
    make_token,
    zitadel,
    sqlite_session_factory,
):
    zitadel.add_user("u-ed", "ed@example.com", ORG, role="editor")
    editor = _auth(make_token(roles=("editor",), user_id="u-ed"))
    high = await _make(api_client, headers=editor, role="editor")
    low = await _make(api_client, headers=editor, role="viewer")

    assert (await api_client.patch("/v1/members/u-ed", json={"role": "viewer"})).status_code == 200
    assert (await api_client.get("/v1/me", headers=_auth(high["key"]))).status_code == 401
    assert (await api_client.get("/v1/me", headers=_auth(low["key"]))).status_code == 200
    events = await _events(sqlite_session_factory, "api_key.revoke")
    assert [e.resource_id for e in events] == [high["id"]]
    assert events[0].details["reason"] == "role changed from editor to viewer"
    assert events[0].actor_id == "user-test"


async def test_removing_a_member_revokes_all_their_keys(
    api_client,
    make_token,
    zitadel,
    sqlite_session_factory,
):
    zitadel.add_user("u-v", "v@example.com", ORG, role="viewer")
    viewer = _auth(make_token(roles=("viewer",), user_id="u-v"))
    one = await _make(api_client, headers=viewer)
    two = await _make(api_client, headers=viewer)
    other_org = _auth(make_token(org_id="org-other", roles=("viewer",), user_id="u-v"))
    elsewhere = await _make(api_client, headers=other_org)

    assert (await api_client.delete("/v1/members/u-v")).status_code == 204
    for created in (one, two):
        assert (await api_client.get("/v1/me", headers=_auth(created["key"]))).status_code == 401
    # Their key in another org isn't touched.
    assert (await api_client.get("/v1/me", headers=_auth(elsewhere["key"]))).status_code == 200
    events = await _events(sqlite_session_factory, "api_key.revoke")
    assert {e.resource_id for e in events} == {one["id"], two["id"]}
    assert all(e.details["reason"] == "member removed" for e in events)


async def test_handing_over_revokes_the_callers_keys_above_their_new_role(
    api_client,
    zitadel,
):
    zitadel.add_user("u-ed", "ed@example.com", ORG, role="editor")
    admin_key = await _make(api_client, role="admin")
    editor_key = await _make(api_client, role="editor")
    resp = await api_client.post("/v1/members/u-ed/handover", json={"your_role": "editor"})
    assert resp.status_code == 200
    assert (await api_client.get("/v1/me", headers=_auth(admin_key["key"]))).status_code == 401
    assert (await api_client.get("/v1/me", headers=_auth(editor_key["key"]))).status_code == 200


@pytest.mark.parametrize(
    "key,prefix",
    [
        ("sfk_0123abcd_" + "x" * 43, "0123abcd"),
        ("sfk_0123ABCD_" + "x" * 43, None),
        ("sfk_0123abcd_short", None),
        ("sfk_0123abc_" + "x" * 43, None),
        ("Bearer", None),
    ],
)
def test_parse_prefix(key, prefix):
    assert api_keys.parse_prefix(key) == prefix


def test_generated_keys_parse_and_are_redacted():
    from app.security.redaction import redact

    for _ in range(50):
        key, prefix = api_keys.generate_key()
        assert api_keys.parse_prefix(key) == prefix
        assert key not in redact(f"curl -H 'X: {key}'")


# --- the owner is checked against Zitadel -------------------------------------------------


@pytest.fixture(autouse=True)
def _no_kept_owner_answers():
    api_key_owners.clear_cache()
    yield
    api_key_owners.clear_cache()


@pytest.fixture
def checked(monkeypatch, tmp_path, zitadel):
    """Keys are checked against the fake Zitadel, as with a service
    credential. Answers aren't reused (TTL 0) unless a test says so;
    `checked.down = True` makes Zitadel answer 503."""
    pat = tmp_path / "check.pat"
    pat.write_text("test-pat\n")
    settings = Settings(
        zitadel_api_token_path=str(pat),
        zitadel_api_url="http://zitadel:8080",
        api_key_owner_check_seconds=0,
    )
    zitadel.down = False

    def handler(request: httpx.Request) -> httpx.Response:
        if zitadel.down:
            return httpx.Response(503, json={"message": "unavailable"})
        return zitadel.handler(request)

    monkeypatch.setattr(api_key_owners, "get_settings", lambda: settings)
    monkeypatch.setattr(
        api_key_owners,
        "members_client",
        lambda org: ZitadelMembers(settings, org, transport=httpx.MockTransport(handler)),
    )
    zitadel.check_settings = settings
    return zitadel


def _grant(fake: FakeZitadel, user_id: str) -> dict:
    return next(g for g in fake.grants.values() if g["userId"] == user_id and g["org"] == ORG)


async def _me(api_client, key: str) -> int:
    return (await api_client.get("/v1/me", headers=_auth(key))).status_code


async def _revoked(factory, key_id: str) -> bool:
    async with factory() as session:
        return (await session.get(ApiKey, key_id)).revoked_at is not None


async def test_a_role_lowered_in_zitadel_revokes_keys_above_it(
    api_client, make_token, checked, sqlite_session_factory
):
    checked.add_user("u-ed", "ed@example.com", ORG, role="editor")
    editor = _auth(make_token(roles=("editor",), user_id="u-ed"))
    high = await _make(api_client, headers=editor, role="editor")
    low = await _make(api_client, headers=editor, role="viewer")
    assert await _me(api_client, high["key"]) == 200

    _grant(checked, "u-ed")["roleKeys"] = ["viewer"]  # changed in Zitadel itself
    assert await _me(api_client, high["key"]) == 401
    assert await _me(api_client, low["key"]) == 200
    events = await _events(sqlite_session_factory, "api_key.revoke")
    assert [e.resource_id for e in events] == [high["id"]]
    assert events[0].actor_type == "system"
    assert events[0].actor_id == "zitadel-check"
    assert events[0].details["reason"] == "owner's role is now viewer"
    # Revoked for good: the role coming back doesn't bring the key back.
    _grant(checked, "u-ed")["roleKeys"] = ["editor"]
    assert await _me(api_client, high["key"]) == 401


@pytest.mark.parametrize(
    "change,reason",
    [
        ("deactivate", "owner was deactivated or removed in Zitadel"),
        # A deleted user has no grant left in the org, and the check only
        # asks Zitadel about ids it listed itself, so this reads as a lost role.
        ("delete", "owner no longer has a role in this organization"),
        ("ungrant", "owner no longer has a role in this organization"),
    ],
)
async def test_an_owner_gone_from_zitadel_loses_their_keys(
    api_client, make_token, checked, sqlite_session_factory, change, reason
):
    checked.add_user("u-v", "v@example.com", ORG, role="viewer")
    key = await _make(api_client, headers=_auth(make_token(roles=("viewer",), user_id="u-v")))
    grant = _grant(checked, "u-v")
    if change == "deactivate":
        checked.users["u-v"]["state"] = "USER_STATE_INACTIVE"
    elif change == "delete":
        del checked.users["u-v"]
        del checked.grants[grant["id"]]
    else:
        del checked.grants[grant["id"]]
    assert await _me(api_client, key["key"]) == 401
    assert await _revoked(sqlite_session_factory, key["id"])
    events = await _events(sqlite_session_factory, "api_key.revoke")
    assert [e.details["reason"] for e in events] == [reason]


async def test_a_locked_owner_is_refused_but_keeps_the_key(
    api_client, checked, sqlite_session_factory
):
    key = await _make(api_client, role="admin")
    checked.users["user-test"]["state"] = "USER_STATE_LOCKED"
    assert await _me(api_client, key["key"]) == 401
    assert not await _revoked(sqlite_session_factory, key["id"])
    checked.users["user-test"]["state"] = "USER_STATE_ACTIVE"
    assert await _me(api_client, key["key"]) == 200
    assert await _events(sqlite_session_factory, "api_key.revoke") == []


async def test_personal_keys_are_checked_too(api_client, make_token, checked):
    checked.add_user("solo", "solo@example.com", "org-solo")
    solo = _auth(make_token(org_id=None, roles=(), user_id="solo"))
    key = (await _make(api_client, headers=solo, role="admin"))["key"]
    assert await _me(api_client, key) == 200
    checked.users["solo"]["state"] = "USER_STATE_INACTIVE"
    assert await _me(api_client, key) == 401


async def test_without_zitadel_a_recent_answer_is_used_else_503(
    api_client, checked, monkeypatch
):
    key = (await _make(api_client))["key"]
    checked.down = True
    resp = await api_client.get("/v1/me", headers=_auth(key))
    assert resp.status_code == 503
    assert "try again" in resp.json()["detail"]
    checked.down = False
    assert await _me(api_client, key) == 200
    checked.down = True
    assert await _me(api_client, key) == 200  # the answer from a moment ago
    monkeypatch.setattr(api_key_owners, "STALE_FOR", 0.0)
    assert await _me(api_client, key) == 503


async def test_answers_are_reused_for_a_short_while(api_client, checked, monkeypatch):
    settings = checked.check_settings.model_copy(update={"api_key_owner_check_seconds": 60})
    monkeypatch.setattr(api_key_owners, "get_settings", lambda: settings)
    key = (await _make(api_client, role="admin"))["key"]
    assert await _me(api_client, key) == 200
    asked = len(checked.requests)
    _grant(checked, "user-test")["roleKeys"] = ["viewer"]
    assert await _me(api_client, key) == 200  # still the kept answer
    assert len(checked.requests) == asked
    api_key_owners.clear_cache()  # as after api_key_owner_check_seconds
    assert await _me(api_client, key) == 401


async def _idle_for(factory, key_id: str, hours: int) -> None:
    async with factory() as session:
        row = await session.get(ApiKey, key_id)
        row.created_at = api_keys.now() - timedelta(hours=hours)
        row.last_used_at = None
        await session.commit()


async def test_the_sweep_revokes_idle_keys_only_when_zitadel_disagrees(
    api_client, make_token, checked, sqlite_session_factory
):
    checked.add_user("u-ed", "ed@example.com", ORG, role="editor")
    checked.add_user("u-v", "v@example.com", ORG, role="viewer")
    editor = _auth(make_token(roles=("editor",), user_id="u-ed"))
    viewer = _auth(make_token(roles=("viewer",), user_id="u-v"))
    idle_demoted = await _make(api_client, headers=editor, role="editor")
    recent_demoted = await _make(api_client, headers=editor, role="editor")
    idle_fine = await _make(api_client, headers=viewer)
    await _idle_for(sqlite_session_factory, idle_demoted["id"], 100)
    await _idle_for(sqlite_session_factory, idle_fine["id"], 100)
    await _idle_for(sqlite_session_factory, recent_demoted["id"], 1)
    _grant(checked, "u-ed")["roleKeys"] = ["viewer"]

    revoked = await api_keys.sweep_idle_keys(sqlite_session_factory, timedelta(hours=72))
    assert [row.id for row in revoked] == [idle_demoted["id"]]
    # Being idle alone revokes nothing; a recent key is checked on its next use.
    assert not await _revoked(sqlite_session_factory, idle_fine["id"])
    assert not await _revoked(sqlite_session_factory, recent_demoted["id"])
    events = await _events(sqlite_session_factory, "api_key.revoke")
    assert [(e.resource_id, e.actor_id) for e in events] == [(idle_demoted["id"], "zitadel-check")]


async def test_the_sweep_skips_keys_it_cant_check(api_client, checked, sqlite_session_factory):
    key = await _make(api_client)
    await _idle_for(sqlite_session_factory, key["id"], 100)
    checked.down = True
    assert await api_keys.sweep_idle_keys(sqlite_session_factory, timedelta(hours=72)) == []
    assert not await _revoked(sqlite_session_factory, key["id"])


async def test_without_a_zitadel_credential_nothing_is_checked(api_client, sqlite_session_factory):
    key = await _make(api_client)
    await _idle_for(sqlite_session_factory, key["id"], 100)
    assert await api_keys.sweep_idle_keys(sqlite_session_factory, timedelta(hours=72)) == []
    assert await _me(api_client, key["key"]) == 200
