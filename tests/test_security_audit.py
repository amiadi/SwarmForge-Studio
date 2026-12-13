"""The append-only, hash-chained audit log (app/security/audit.py) and
its endpoints.
"""

import logging

from sqlalchemy import select, update

from app.security import audit
from app.security.models import GENESIS_HASH, AuditEvent

ORG = "org-test"


async def _record(factory, action="thing.done", org_id=ORG, **kwargs):
    return await audit.record_event(
        org_id=org_id, action=action, actor_id="u1", session_factory=factory, **kwargs
    )


# --- Chain --------------------------------------------------------------------


async def test_events_form_a_hash_chain(sqlite_session_factory):
    first = await _record(sqlite_session_factory, "a")
    second = await _record(sqlite_session_factory, "b")
    other_org = await _record(sqlite_session_factory, "a", org_id="org-other")

    assert (first.seq, second.seq, other_org.seq) == (1, 2, 1)
    assert first.prev_hash == GENESIS_HASH
    assert second.prev_hash == first.hash
    assert other_org.prev_hash == GENESIS_HASH
    assert first.hash == audit.compute_hash(first)

    async with sqlite_session_factory() as session:
        result = await audit.verify_chain(session, ORG)
    assert result.ok
    assert (result.events_checked, result.head_seq, result.head_hash) == (2, 2, second.hash)


async def test_empty_chain_verifies(sqlite_session_factory):
    async with sqlite_session_factory() as session:
        result = await audit.verify_chain(session, ORG)
    assert result.ok
    assert result.head_hash == GENESIS_HASH


async def test_verify_detects_a_modified_event(sqlite_session_factory):
    for action in ("a", "b", "c"):
        await _record(sqlite_session_factory, action)
    async with sqlite_session_factory() as session:
        # SQLite has no append-only trigger (Postgres does); this simulates
        # someone editing the table directly.
        await session.execute(
            update(AuditEvent).where(AuditEvent.seq == 2).values(outcome="denied")
        )
        await session.commit()
        result = await audit.verify_chain(session, ORG)
    assert not result.ok
    assert result.first_invalid_seq == 2
    assert "modified" in result.reason


async def test_verify_detects_a_deleted_event(sqlite_session_factory):
    for action in ("a", "b", "c"):
        await _record(sqlite_session_factory, action)
    async with sqlite_session_factory() as session:
        row = (await session.scalars(select(AuditEvent).where(AuditEvent.seq == 2))).one()
        await session.delete(row)
        await session.commit()
        result = await audit.verify_chain(session, ORG)
    assert not result.ok
    assert result.first_invalid_seq == 2
    assert "missing" in result.reason


async def test_verify_detects_a_rewritten_chain_link(sqlite_session_factory):
    for action in ("a", "b"):
        await _record(sqlite_session_factory, action)
    async with sqlite_session_factory() as session:
        row = (await session.scalars(select(AuditEvent).where(AuditEvent.seq == 2))).one()
        row.prev_hash = "f" * 64
        row.hash = audit.compute_hash(row)  # consistent with itself, not with seq 1
        await session.commit()
        result = await audit.verify_chain(session, ORG)
    assert not result.ok
    assert "prev_hash" in result.reason


async def test_verify_walks_in_batches(sqlite_session_factory):
    for i in range(7):
        await _record(sqlite_session_factory, f"a{i}")
    async with sqlite_session_factory() as session:
        result = await audit.verify_chain(session, ORG, batch_size=3)
    assert result.ok
    assert result.events_checked == 7


async def test_secrets_are_redacted_from_details(sqlite_session_factory):
    event = await _record(
        sqlite_session_factory,
        details={"token": "abc123", "note": "used Bearer abcdefghijklmnop"},
    )
    assert "abc123" not in str(event.details)
    assert "abcdefghijklmnop" not in str(event.details)


async def test_failed_write_is_logged_not_raised(caplog):
    def broken_factory():
        raise RuntimeError("database is down")

    with caplog.at_level(logging.ERROR):
        result = await audit.record_event(
            org_id=ORG, action="x", session_factory=broken_factory
        )
    assert result is None
    assert "AUDIT WRITE FAILED" in caplog.text


# --- API ----------------------------------------------------------------------


async def test_api_actions_are_audited(api_client):
    swarm = await api_client.post(
        "/v1/swarms",
        json={"name": "s", "agents": [{"name": "a", "model": "m", "system_prompt": "p"}]},
    )
    connection = await api_client.post(
        "/v1/connections",
        json={
            "kind": "github",
            "name": "repo",
            "config": {"repo": "acme/widgets"},
            "secret": {"token": "ghp_supersecretvalue123"},
        },
    )
    await api_client.delete(f"/v1/connections/{connection.json()['id']}")

    resp = await api_client.get("/v1/audit/events")
    assert resp.status_code == 200
    events = resp.json()
    assert [e["action"] for e in events] == [
        "connection.delete",
        "connection.create",
        "swarm.create",
    ]
    assert resp.headers["X-Total-Count"] == "3"
    assert events[2]["resource_id"] == swarm.json()["id"]
    assert all(e["actor_id"] == "user-test" and e["org_id"] == ORG for e in events)
    assert "ghp_supersecretvalue123" not in resp.text


async def test_audit_reads_are_audited_and_filterable(api_client):
    await api_client.put("/v1/security/tool-policy", json={"denied_tools": ["x"]})
    await api_client.get("/v1/audit/events")

    reads = (await api_client.get("/v1/audit/events?action=audit.*")).json()
    assert [e["action"] for e in reads] == ["audit.read"]
    paged = await api_client.get("/v1/audit/events?limit=1&offset=1")
    assert len(paged.json()) == 1


async def test_audit_log_is_admin_only_and_denials_are_audited(api_client, make_token):
    editor = {"Authorization": f"Bearer {make_token(roles=('editor',), user_id='ed')}"}
    assert (await api_client.get("/v1/audit/events", headers=editor)).status_code == 403
    assert (await api_client.get("/v1/audit/verify", headers=editor)).status_code == 403

    denied = (await api_client.get("/v1/audit/events?action=authz.denied")).json()
    assert len(denied) == 2
    assert denied[0]["actor_id"] == "ed"
    assert denied[0]["outcome"] == "denied"
    assert denied[0]["details"]["path"] == "/v1/audit/verify"


async def test_audit_log_is_per_org(api_client, make_token):
    other_admin = {"Authorization": f"Bearer {make_token(org_id='org-other', user_id='o')}"}
    await api_client.post(
        "/v1/swarms",
        json={"name": "s", "agents": [{"name": "a", "model": "m", "system_prompt": "p"}]},
    )

    theirs = (await api_client.get("/v1/audit/events", headers=other_admin)).json()
    assert theirs == []


async def test_verify_endpoint(api_client):
    await api_client.put("/v1/security/tool-policy", json={"denied_tools": ["x"]})
    resp = await api_client.get("/v1/audit/verify")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["head_seq"] == 1
    assert len(body["head_hash"]) == 64


async def test_my_audit_events_span_orgs(api_client, make_token):
    for org in ("org-a", "org-b"):
        headers = {"Authorization": f"Bearer {make_token(org_id=org, user_id='same-user')}"}
        await api_client.put(
            "/v1/security/tool-policy", json={"denied_tools": ["x"]}, headers=headers
        )
    viewer = {"Authorization": f"Bearer {make_token(roles=('viewer',), user_id='same-user')}"}

    resp = await api_client.get("/v1/me/audit/events", headers=viewer)

    assert resp.status_code == 200
    assert {e["org_id"] for e in resp.json()} == {"org-a", "org-b"}
    assert resp.headers["X-Total-Count"] == "2"
