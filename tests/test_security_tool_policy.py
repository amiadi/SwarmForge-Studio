"""Org tool policies: the policy logic, its API, and where it's enforced
(swarm creation, run start, and the worker activity).
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from app.durable.activities import RunAgentStepInput, run_agent_step
from app.providers import LLMResponse, ToolCall
from app.security.tool_policy import (
    ToolPolicy,
    ToolPolicyViolation,
    check_requested_names,
    enforce,
)
from app.tools import ToolSpec, register_tool


def _spec(name: str, permissions=frozenset()) -> ToolSpec:
    return ToolSpec(
        name=name,
        description="d",
        parameters={"type": "object"},
        handler=lambda args: f"{name} ran",
        permissions=frozenset(permissions),
    )


# --- Policy logic -------------------------------------------------------------


def test_empty_policy_is_unrestricted():
    assert ToolPolicy().is_unrestricted()
    assert ToolPolicy.from_dict(None).is_unrestricted()
    assert ToolPolicy().name_refusal("anything") is None


def test_allow_list_with_patterns():
    policy = ToolPolicy(allowed_tools=["calc_*", "web_search"])
    assert policy.name_refusal("calc_add") is None
    assert policy.name_refusal("web_search") is None
    assert "allowed tools" in policy.name_refusal("shell_exec")


def test_deny_wins_over_allow():
    policy = ToolPolicy(allowed_tools=["slack_*"], denied_tools=["slack_post_*"])
    assert policy.name_refusal("slack_search_messages") is None
    assert "denied" in policy.name_refusal("slack_post_message")


def test_denied_permissions_refuse_tools_that_declare_them():
    policy = ToolPolicy(denied_permissions=["external_write"])
    assert policy.tool_refusal(_spec("reader", {"network"})) is None
    assert "external_write" in policy.tool_refusal(_spec("writer", {"network", "external_write"}))


def test_round_trip_through_dict():
    policy = ToolPolicy(
        allowed_tools=["a"],
        denied_tools=["b"],
        denied_permissions=["network"],
        max_timeout_seconds=5,
        max_output_chars=1000,
    )
    assert ToolPolicy.from_dict(policy.to_dict()) == policy


def test_check_requested_names_handles_connected_tools():
    providers = {"slack": ["slack_search_messages", "slack_post_message"]}
    only_reads = ToolPolicy(denied_tools=["slack_post_message"])
    no_slack = ToolPolicy(denied_tools=["slack_*"])

    assert check_requested_names(only_reads, ["connected:slack"], providers) == []
    assert check_requested_names(no_slack, ["connected:slack"], providers)
    assert check_requested_names(no_slack, ["connected:*"], providers) == []


def test_enforce_fails_explicit_tools_and_drops_expanded_ones():
    policy = ToolPolicy(denied_permissions=["external_write"])
    reader, writer = _spec("reader", {"network"}), _spec("writer", {"external_write"})

    assert enforce(policy, ["connected:*"], [reader, writer]) == (reader,)
    with pytest.raises(ToolPolicyViolation):
        enforce(policy, ["reader", "writer"], [reader, writer])
    assert enforce(None, ["writer"], [writer]) == (writer,)


def test_built_in_integration_tools_declare_their_permissions():
    from app.integrations.base import ConnectedAccount
    from app.integrations.config import IntegrationSettings
    from app.integrations.confluence import ConfluenceProvider
    from app.integrations.slack import SlackProvider

    account = ConnectedAccount("acc", "Acme", {"team_id": "T1", "cloud_id": "c1"})
    tools = [
        tool
        for provider in (SlackProvider, ConfluenceProvider)
        for tool in provider(IntegrationSettings()).build_tools("token", account)
    ]
    assert tools
    for tool in tools:
        assert {"network", "credentials"} <= tool.permissions, tool.name
    writes = {tool.name for tool in tools if "external_write" in tool.permissions}
    assert writes == {"slack_post_message", "confluence_create_page", "confluence_update_page"}


# --- API ----------------------------------------------------------------------


async def test_policy_defaults_to_unrestricted(api_client):
    resp = await api_client.get("/v1/security/tool-policy")
    assert resp.status_code == 200
    body = resp.json()
    assert body["allowed_tools"] is None
    assert body["denied_tools"] == []
    assert body["updated_at"] is None


async def test_admin_sets_and_clears_policy(api_client):
    put = await api_client.put(
        "/v1/security/tool-policy",
        json={"denied_tools": ["shell_*"], "max_timeout_seconds": 30},
    )
    assert put.status_code == 200
    assert put.json()["denied_tools"] == ["shell_*"]
    assert put.json()["updated_by"] == "user-test"

    assert (await api_client.get("/v1/security/tool-policy")).json()["max_timeout_seconds"] == 30

    assert (await api_client.delete("/v1/security/tool-policy")).status_code == 204
    assert (await api_client.get("/v1/security/tool-policy")).json()["denied_tools"] == []


@pytest.mark.parametrize(
    "body",
    [
        {"denied_permissions": ["telepathy"]},
        {"denied_tools": [""]},
        {"max_timeout_seconds": 0},
        {"max_output_chars": 10},
    ],
)
async def test_invalid_policy_is_422(api_client, body):
    resp = await api_client.put("/v1/security/tool-policy", json=body)
    assert resp.status_code == 422


async def test_only_admins_change_the_policy(api_client, make_token):
    editor = {"Authorization": f"Bearer {make_token(roles=('editor',))}"}
    resp = await api_client.put(
        "/v1/security/tool-policy", json={"denied_tools": ["x"]}, headers=editor
    )
    assert resp.status_code == 403
    viewer = {"Authorization": f"Bearer {make_token(roles=('viewer',))}"}
    assert (await api_client.get("/v1/security/tool-policy", headers=viewer)).status_code == 200


async def test_policy_change_is_audited(api_client):
    await api_client.put("/v1/security/tool-policy", json={"denied_tools": ["a"]})
    await api_client.put("/v1/security/tool-policy", json={"denied_tools": ["b"]})

    events = (await api_client.get("/v1/audit/events?action=tool_policy.update")).json()
    assert len(events) == 2
    assert events[0]["details"]["before"]["denied_tools"] == ["a"]
    assert events[0]["details"]["after"]["denied_tools"] == ["b"]


def _swarm(tool_names):
    return {
        "name": "s",
        "agents": [{"name": "a", "model": "m", "system_prompt": "p", "tool_names": tool_names}],
    }


async def test_swarm_with_a_refused_tool_is_403_and_audited(api_client):
    await api_client.put("/v1/security/tool-policy", json={"denied_tools": ["shell_*"]})

    resp = await api_client.post("/v1/swarms", json=_swarm(["shell_exec"]))
    assert resp.status_code == 403
    assert "shell_exec" in resp.json()["detail"]

    events = (await api_client.get("/v1/audit/events?action=swarm.create")).json()
    assert events[0]["outcome"] == "denied"

    assert (await api_client.post("/v1/swarms", json=_swarm(["calc"]))).status_code == 201


@patch("app.api.service.Client")
async def test_run_start_carries_a_policy_snapshot(mock_client_cls, api_client):
    mock_client = AsyncMock()
    mock_client.start_workflow = AsyncMock(return_value=MagicMock())
    mock_client_cls.connect = AsyncMock(return_value=mock_client)
    swarm_id = (await api_client.post("/v1/swarms", json=_swarm(["calc"]))).json()["id"]
    await api_client.put(
        "/v1/security/tool-policy", json={"denied_permissions": ["external_write"]}
    )

    resp = await api_client.post(
        f"/v1/swarms/{swarm_id}/runs",
        json={"task": "t", "credential": {"kind": "api_key", "api_key": "sk-test"}},
    )

    assert resp.status_code == 201
    workflow_input = mock_client.start_workflow.call_args.args[1]
    assert workflow_input.tool_policy["denied_permissions"] == ["external_write"]


@patch("app.api.service.Client")
async def test_run_start_is_refused_when_the_policy_changed(mock_client_cls, api_client):
    mock_client = AsyncMock()
    mock_client_cls.connect = AsyncMock(return_value=mock_client)
    swarm_id = (await api_client.post("/v1/swarms", json=_swarm(["calc"]))).json()["id"]
    await api_client.put("/v1/security/tool-policy", json={"denied_tools": ["calc"]})

    resp = await api_client.post(
        f"/v1/swarms/{swarm_id}/runs",
        json={"task": "t", "credential": {"kind": "api_key", "api_key": "sk-test"}},
    )

    assert resp.status_code == 403
    mock_client.start_workflow.assert_not_called()
    events = (await api_client.get("/v1/audit/events?action=run.start")).json()
    assert events[0]["outcome"] == "denied"
    assert "sk-test" not in str(events)


# --- Worker enforcement -------------------------------------------------------


def _step(tool_names, policy):
    return RunAgentStepInput(
        agent_name="a",
        model="m",
        system_prompt="s",
        context="c",
        credential_kind="api_key",
        api_key="k",
        tool_names=tool_names,
        tool_policy=policy,
    )


@patch("app.durable.activities.get_provider")
async def test_activity_fails_permanently_on_a_refused_tool(mock_get_provider):
    register_tool(_spec("policy_test_writer", {"external_write"}))
    mock_get_provider.return_value = MagicMock()

    with pytest.raises(ApplicationError) as excinfo:
        await ActivityEnvironment().run(
            run_agent_step,
            _step(["policy_test_writer"], {"denied_permissions": ["external_write"]}),
        )
    assert excinfo.value.non_retryable
    mock_get_provider.return_value.complete.assert_not_called()


@patch("app.durable.activities.get_provider")
async def test_activity_applies_the_policy_timeout(mock_get_provider):
    import time

    def slow(args):
        time.sleep(3)
        return "late"

    register_tool(
        ToolSpec(name="policy_test_slow", description="d", parameters={}, handler=slow)
    )
    provider = MagicMock()
    provider.complete.side_effect = [
        LLMResponse(
            content="",
            model="m",
            raw={},
            tool_calls=(ToolCall(id="c", name="policy_test_slow", arguments={}),),
        ),
        LLMResponse(content="done", model="m", raw={}),
    ]
    mock_get_provider.return_value = provider

    result = await ActivityEnvironment().run(
        run_agent_step, _step(["policy_test_slow"], {"max_timeout_seconds": 0.2})
    )

    assert result == "done"
    tool_message = next(
        m for m in provider.complete.call_args_list[1].kwargs["messages"] if m.role == "tool"
    )
    assert "timed out after 0.2s" in tool_message.content
