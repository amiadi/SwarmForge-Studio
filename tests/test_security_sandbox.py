"""Tool execution limits and process isolation (app/security/sandbox.py)."""

import os
import time

import pytest

from app.security import kernel_sandbox
from app.security.sandbox import ExecutionLimits, execute_tool, handler_reference
from app.tools.base import ToolSpec
from tests import sandbox_tools

# These tests are about process limits; the kernel sandbox has its own
# (tests/test_security_isolation.py). Strict where the host supports it.
MODE = "best_effort" if kernel_sandbox.capabilities().missing_for(network=False) else "strict"
LIMITS = ExecutionLimits(timeout_seconds=10, max_output_chars=5000, memory_mb=512, sandbox=MODE)


def _tool(handler, isolate=False, permissions=frozenset(), name="t") -> ToolSpec:
    return ToolSpec(
        name=name,
        description="d",
        parameters={"type": "object"},
        handler=handler,
        isolate=isolate,
        permissions=permissions,
    )


# --- In process -------------------------------------------------------------


def test_in_process_tool_returns_its_result():
    assert execute_tool(_tool(lambda args: f"hi {args['n']}"), {"n": 1}, LIMITS) == "hi 1"


def test_in_process_non_string_result_is_stringified():
    assert execute_tool(_tool(lambda args: 42), {}, LIMITS) == "42"


def test_in_process_timeout_returns_an_error_instead_of_hanging():
    started = time.monotonic()
    result = execute_tool(
        _tool(lambda args: time.sleep(5) or "late", name="slow"),
        {},
        ExecutionLimits(timeout_seconds=0.2),
    )
    assert time.monotonic() - started < 2
    assert result == "Error: tool 'slow' timed out after 0.2s"


def test_in_process_error_is_redacted():
    def fail(args):
        raise RuntimeError("bad token: Bearer abcdefghijklmnopqrstu")

    result = execute_tool(_tool(fail), {}, LIMITS)
    assert result.startswith("Error: ")
    assert "abcdefghijklmnopqrstu" not in result


def test_output_is_capped():
    result = execute_tool(
        _tool(lambda args: "y" * 500), {}, ExecutionLimits(max_output_chars=100)
    )
    assert result.startswith("y" * 100)
    assert result.endswith("[output truncated]")
    assert len(result) < 150


def test_limits_from_settings_are_lowered_by_policy_caps(monkeypatch):
    from app.api.config import Settings

    monkeypatch.setattr(
        "app.api.config.get_settings",
        lambda: Settings(
            tool_timeout_seconds=60, tool_max_output_chars=1000, tool_env_passthrough="A, B"
        ),
    )
    limits = ExecutionLimits.from_settings(max_timeout_seconds=5, max_output_chars=5000)
    assert limits.timeout_seconds == 5
    assert limits.max_output_chars == 1000  # a policy can't raise the platform's cap
    assert limits.env_passthrough == ("A", "B")


# --- Handler references -----------------------------------------------------


def test_handler_reference_for_module_level_function():
    assert handler_reference(sandbox_tools.echo) == ("tests.sandbox_tools", "echo")


def test_handler_reference_refuses_lambdas_and_closures():
    def inner(args):
        return "x"

    assert handler_reference(lambda args: "x") is None
    assert handler_reference(inner) is None


# --- Isolated (child process) -----------------------------------------------


def test_isolated_tool_runs_in_a_child_process():
    result = execute_tool(_tool(sandbox_tools.echo, isolate=True), {"text": "hello"}, LIMITS)
    assert result == "echo:hello"


def test_isolated_tool_gets_a_clean_environment(monkeypatch):
    monkeypatch.setenv("SWARMFORGE_SECRETS_KEY", "should-not-leak")
    monkeypatch.setenv("OPENAI_API_KEY", "should-not-leak")
    monkeypatch.setenv("ALLOWED_FOR_TOOL", "yes")
    limits = ExecutionLimits(
        timeout_seconds=10, env_passthrough=("ALLOWED_FOR_TOOL",), sandbox=MODE
    )

    names = execute_tool(_tool(sandbox_tools.show_environment, isolate=True), {}, limits)

    assert "SWARMFORGE_SECRETS_KEY" not in names
    assert "OPENAI_API_KEY" not in names
    assert "ALLOWED_FOR_TOOL" in names.split(",")


def test_isolated_tool_runs_in_a_private_temporary_directory():
    cwd = execute_tool(_tool(sandbox_tools.where_am_i, isolate=True), {}, LIMITS)
    assert os.path.basename(cwd).startswith("swarmforge-tool-")
    assert cwd != os.getcwd()
    assert not os.path.exists(cwd)  # removed after the call


def test_isolated_tool_prints_cannot_corrupt_the_result():
    assert execute_tool(_tool(sandbox_tools.noisy, isolate=True), {}, LIMITS) == "quiet result"


def test_isolated_tool_is_killed_at_the_timeout():
    started = time.monotonic()
    result = execute_tool(
        _tool(sandbox_tools.sleep_forever, isolate=True, name="sleeper"),
        {},
        ExecutionLimits(timeout_seconds=1, sandbox=MODE),
    )
    assert time.monotonic() - started < 5
    assert result == "Error: tool 'sleeper' timed out after 1s"


def test_isolated_tool_output_is_capped():
    result = execute_tool(
        _tool(sandbox_tools.big_output, isolate=True),
        {"size": 50_000},
        ExecutionLimits(timeout_seconds=10, max_output_chars=1000, sandbox=MODE),
    )
    assert len(result) < 1100
    assert result.endswith("[output truncated]")


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX resource limits")
def test_isolated_tool_memory_is_limited():
    result = execute_tool(
        _tool(sandbox_tools.eat_memory, isolate=True),
        {},
        ExecutionLimits(timeout_seconds=20, memory_mb=256, sandbox=MODE),
    )
    assert result.startswith("Error")
    assert "1073741824" not in result


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="RLIMIT_NPROC doesn't apply to root",
)
def test_isolated_tool_cannot_start_processes_unless_it_declares_it():
    denied = execute_tool(_tool(sandbox_tools.start_process, isolate=True), {}, LIMITS)
    assert denied.startswith("Error")

    allowed = execute_tool(
        _tool(sandbox_tools.start_process, isolate=True, permissions=frozenset({"subprocess"})),
        {},
        LIMITS,
    )
    assert allowed == "true"


def test_isolated_tool_error_is_reported_and_redacted():
    result = execute_tool(_tool(sandbox_tools.fail_with_secret, isolate=True), {}, LIMITS)
    assert result.startswith("Error: RuntimeError")
    assert "abcdefghijklmnopqrstuvwxyz" not in result


def test_isolated_tool_crash_is_reported():
    result = execute_tool(_tool(sandbox_tools.crash, isolate=True, name="crasher"), {}, LIMITS)
    assert result == "Error: tool 'crasher' failed in its sandbox: it exited with status 3"


def test_isolated_lambda_is_refused():
    result = execute_tool(_tool(lambda args: "x", isolate=True, name="anon"), {}, LIMITS)
    assert "must run isolated" in result


# --- Wiring -----------------------------------------------------------------


def test_plugin_tools_are_isolated_by_default(monkeypatch):
    from unittest.mock import MagicMock

    from app.tools import get_tool, plugins, registry

    entry_point = MagicMock()
    entry_point.name = "p"
    entry_point.value = "tests.sandbox_tools:echo"
    entry_point.load.return_value = _tool(sandbox_tools.echo, name="plugin_echo")
    monkeypatch.setattr(plugins, "entry_points", lambda group: [entry_point])
    try:
        plugins.load_tool_plugins()
        assert get_tool("plugin_echo").isolate is True
    finally:
        registry._registry.pop("plugin_echo", None)


def test_plugin_isolation_can_be_turned_off(monkeypatch):
    from unittest.mock import MagicMock

    from app.api.config import Settings
    from app.tools import get_tool, plugins, registry

    monkeypatch.setattr(
        "app.api.config.get_settings",
        lambda: Settings(plugin_tool_isolation="in_process", tool_sandbox="best_effort"),
    )
    entry_point = MagicMock()
    entry_point.name = "p"
    entry_point.value = "x"
    entry_point.load.return_value = _tool(sandbox_tools.echo, name="plugin_echo2")
    monkeypatch.setattr(plugins, "entry_points", lambda group: [entry_point])
    try:
        plugins.load_tool_plugins()
        assert get_tool("plugin_echo2").isolate is False
    finally:
        registry._registry.pop("plugin_echo2", None)


def test_strict_sandbox_always_isolates_plugins(monkeypatch):
    from unittest.mock import MagicMock

    from app.api.config import Settings
    from app.tools import get_tool, plugins, registry

    monkeypatch.setattr(
        "app.api.config.get_settings",
        lambda: Settings(plugin_tool_isolation="in_process", tool_sandbox="strict"),
    )
    entry_point = MagicMock()
    entry_point.name = "p"
    entry_point.value = "x"
    entry_point.load.return_value = _tool(sandbox_tools.echo, name="plugin_echo3")
    monkeypatch.setattr(plugins, "entry_points", lambda group: [entry_point])
    try:
        plugins.load_tool_plugins()
        assert get_tool("plugin_echo3").isolate is True
    finally:
        registry._registry.pop("plugin_echo3", None)


def test_agent_turn_runs_tools_through_the_sandbox():
    from unittest.mock import MagicMock

    from app.agents.spec import AgentSpec
    from app.agents.turn import run_agent_turn
    from app.providers import ApiKeyCredential, LLMResponse, ToolCall

    provider = MagicMock()
    provider.complete.side_effect = [
        LLMResponse(
            content="",
            model="m",
            raw={},
            tool_calls=(ToolCall(id="c1", name="iso", arguments={"text": "via child"}),),
        ),
        LLMResponse(content="done", model="m", raw={}),
    ]
    agent = AgentSpec(
        name="a",
        model="m",
        system_prompt="s",
        tools=(_tool(sandbox_tools.echo, isolate=True, name="iso"),),
    )

    assert run_agent_turn(provider, ApiKeyCredential(api_key="k"), agent, "c", LIMITS) == "done"
    tool_message = next(
        m for m in provider.complete.call_args_list[1].kwargs["messages"] if m.role == "tool"
    )
    assert tool_message.content == "echo:via child"
