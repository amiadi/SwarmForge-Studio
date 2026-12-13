"""Tests for the third-party tool SDK's entry-point discovery
(app/tools/plugins.py) — fakes `importlib.metadata.entry_points` itself
(no real pip-installed plugin package needed) but exercises the real
load-then-register path for each supported entry-point shape.
"""

from unittest.mock import MagicMock

import pytest

from app.tools import get_tool, plugins
from app.tools.base import ToolSpec


def _spec(name: str) -> ToolSpec:
    return ToolSpec(name=name, description="d", parameters={}, handler=lambda args: "ok")


def _fake_entry_point(name: str, loaded: object) -> MagicMock:
    entry_point = MagicMock()
    entry_point.name = name
    entry_point.value = f"fake.module:{name}"
    entry_point.load.return_value = loaded
    return entry_point


@pytest.fixture(autouse=True)
def _clear_registry():
    from app.tools import registry

    registry._registry.clear()
    yield
    registry._registry.clear()


def test_loads_a_toolspec_entry_point_directly(monkeypatch):
    monkeypatch.setattr(
        plugins, "entry_points", lambda group: [_fake_entry_point("a", _spec("tool_a"))]
    )

    registered = plugins.load_tool_plugins()

    assert registered == ["tool_a"]
    assert get_tool("tool_a").name == "tool_a"


def test_loads_a_zero_arg_callable_returning_one_toolspec(monkeypatch):
    monkeypatch.setattr(
        plugins, "entry_points", lambda group: [_fake_entry_point("a", lambda: _spec("tool_b"))]
    )

    registered = plugins.load_tool_plugins()

    assert registered == ["tool_b"]


def test_loads_a_callable_returning_a_list_of_toolspecs(monkeypatch):
    monkeypatch.setattr(
        plugins,
        "entry_points",
        lambda group: [_fake_entry_point("a", lambda: [_spec("tool_c"), _spec("tool_d")])],
    )

    registered = plugins.load_tool_plugins()

    assert set(registered) == {"tool_c", "tool_d"}


def test_loads_an_iterable_of_toolspecs_directly(monkeypatch):
    monkeypatch.setattr(
        plugins, "entry_points", lambda group: [_fake_entry_point("a", [_spec("tool_e")])]
    )

    registered = plugins.load_tool_plugins()

    assert registered == ["tool_e"]


def test_a_broken_plugin_is_skipped_not_fatal(monkeypatch):
    broken = _fake_entry_point("broken", None)
    broken.load.side_effect = RuntimeError("boom")
    good = _fake_entry_point("good", _spec("tool_f"))
    monkeypatch.setattr(plugins, "entry_points", lambda group: [broken, good])

    registered = plugins.load_tool_plugins()

    assert registered == ["tool_f"]


def test_an_unsupported_entry_point_shape_is_skipped_not_fatal(monkeypatch):
    bad = _fake_entry_point("bad", 12345)
    good = _fake_entry_point("good", _spec("tool_g"))
    monkeypatch.setattr(plugins, "entry_points", lambda group: [bad, good])

    registered = plugins.load_tool_plugins()

    assert registered == ["tool_g"]


def test_no_plugins_installed_returns_empty_list(monkeypatch):
    monkeypatch.setattr(plugins, "entry_points", lambda group: [])

    assert plugins.load_tool_plugins() == []
