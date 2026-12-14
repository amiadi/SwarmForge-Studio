"""Third-party tool SDK (Phase 4): a pip-installable package registers
its own tools by declaring a `swarmforge.tools` entry point in its own
`pyproject.toml`:

```toml
[project.entry-points."swarmforge.tools"]
my_tools = "my_package.tools:get_tools"
```

`get_tools` (any name) is either a zero-argument callable returning a
`ToolSpec` or an iterable of them, or a `ToolSpec` (or iterable of them)
directly as a module-level value — `load_tool_plugins()` normalizes
either shape and calls `app.tools.register_tool` for each one found.
Nothing else in this app needs to know a given tool came from a
third-party package instead of `app/tools/` itself — once registered,
`app.tools.get_tool(name)` can't tell the difference, the same as any
tool registered directly in `app/durable/worker.py`.

Phase 5: a plugin is third-party code, so by default each of its tools is
registered with `isolate=True` and every call runs in a separate,
resource-limited process with a clean environment (app/security/
sandbox.py). That needs the tool's handler to be a module-level function
importable by name; one that isn't (a lambda, a closure) is still
registered, with a warning, and refused when called. Set
`SWARMFORGE_PLUGIN_TOOL_ISOLATION=in_process` to run plugins inside the
worker instead — except with `SWARMFORGE_TOOL_SANDBOX=strict` (the
default), which always isolates plugins, because a plugin running inside
the worker could read every tenant's data.
"""

import dataclasses
import logging
from collections.abc import Iterable
from importlib.metadata import entry_points

from app.tools.base import ToolSpec
from app.tools.registry import register_tool

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "swarmforge.tools"


def _normalize(loaded: object) -> list[ToolSpec]:
    if isinstance(loaded, ToolSpec):
        return [loaded]
    if callable(loaded) and not isinstance(loaded, Iterable):
        return _normalize(loaded())
    if isinstance(loaded, Iterable):
        return list(loaded)
    raise TypeError(
        f"swarmforge.tools entry point resolved to {loaded!r}, expected a ToolSpec, "
        "an iterable of ToolSpecs, or a zero-argument callable returning either"
    )


def load_tool_plugins() -> list[str]:
    """Discovers and registers every `swarmforge.tools` entry point from
    installed packages. Returns the names of the tools it registered.
    A plugin that fails to load is logged and skipped, not fatal to the
    rest — one broken third-party package shouldn't stop the worker from
    starting at all.
    """
    from app.api.config import get_settings
    from app.security.sandbox import handler_reference

    settings = get_settings()
    isolate = settings.plugin_tool_isolation == "subprocess" or settings.tool_sandbox == "strict"
    if settings.plugin_tool_isolation == "in_process" and isolate:
        logger.warning(
            "SWARMFORGE_PLUGIN_TOOL_ISOLATION=in_process is ignored while "
            "SWARMFORGE_TOOL_SANDBOX=strict: plugin tools still run isolated"
        )
    registered = []
    for entry_point in entry_points(group=ENTRY_POINT_GROUP):
        try:
            loaded = entry_point.load()
            for tool in _normalize(loaded):
                if isolate:
                    tool = dataclasses.replace(tool, isolate=True)
                    if handler_reference(tool.handler) is None:
                        logger.warning(
                            "plugin tool %r (from %r) can't run isolated: its handler isn't a "
                            "module-level function; calls to it will be refused",
                            tool.name,
                            entry_point.value,
                        )
                register_tool(tool)
                registered.append(tool.name)
        except Exception:
            logger.exception(
                "failed loading swarmforge.tools entry point %r from %r",
                entry_point.name,
                entry_point.value,
            )
    return registered
