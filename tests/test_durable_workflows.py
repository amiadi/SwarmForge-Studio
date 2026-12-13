"""Unit tests for the pure, Temporal-independent parts of the swarm
workflow. The @workflow.defn class itself (SwarmWorkflow.run) can only run
inside Temporal's workflow sandbox against a server or the time-skipping
test environment — see the note in the PR description about why that isn't
exercised in this CI (the test-server binary download is blocked by this
sandbox's network policy; it should work fine wherever outbound internet
access to temporal.download is allowed, e.g. most CI runners).
"""

from app.durable.workflows import (
    DEFAULT_MAX_STEPS,
    StepResult,
    SwarmAgentConfig,
    SwarmWorkflowInput,
    SwarmWorkflowResult,
    _render_context,
)


def test_render_context_includes_task_only_with_no_steps():
    assert _render_context("do the thing", []) == "Task: do the thing"


def test_render_context_includes_prior_steps_in_order():
    steps = [StepResult(agent="a1", output="out1"), StepResult(agent="a2", output="out2")]
    context = _render_context("ship it", steps)
    assert context.startswith("Task: ship it")
    assert context.index("out1") < context.index("out2")
    assert "[a1]" in context
    assert "[a2]" in context


def test_swarm_workflow_result_defaults():
    result = SwarmWorkflowResult()
    assert result.steps == []
    assert result.result == ""
    assert result.error is None


def test_swarm_agent_config_defaults():
    config = SwarmAgentConfig(name="planner", model="m", system_prompt="s")
    assert config.name == "planner"
    assert config.model == "m"
    assert config.system_prompt == "s"
    assert config.tool_names == []
    assert config.max_tool_rounds == 5
    assert config.router_name is None


def test_swarm_agent_config_accepts_router_name():
    config = SwarmAgentConfig(name="planner", model="m", system_prompt="s", router_name="my-router")
    assert config.router_name == "my-router"


def test_swarm_workflow_input_defaults_max_steps():
    workflow_input = SwarmWorkflowInput(
        task="t",
        agents=[SwarmAgentConfig(name="a", model="m", system_prompt="s")],
        credential_kind="api_key",
        api_key="k",
    )
    assert workflow_input.max_steps == DEFAULT_MAX_STEPS == 50
