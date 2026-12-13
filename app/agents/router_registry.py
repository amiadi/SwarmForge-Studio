"""A process-local registry mapping router name -> routing callable.

Mirrors `app/tools/registry.py`'s reasoning: a Temporal workflow can only
pass serializable data (a name), not a Python callable, across the
workflow/activity boundary, so `SwarmAgentConfig.router_name` carries a
name and the Temporal activity resolves it from here. A registered router
has the same signature as `AgentSpec.router` on the LangGraph side —
`Callable[[dict], str | None]`, called with a plain dict shaped exactly
like `app.agents.state.SwarmState` (a `TypedDict`, which *is* a dict at
runtime: `{"task", "steps", "result", "error", "step_count", "next_node"}`,
with `steps` a list of `{"agent", "output"}` dicts) — so the same router
function can be written once, registered here, and used by both the
LangGraph graph (passed directly as `AgentSpec(router=...)`) and the
Temporal workflow (`SwarmAgentConfig(router_name=...)`), without caring
which executor is running it.
"""

from collections.abc import Callable

Router = Callable[[dict], "str | None"]

_registry: dict[str, Router] = {}


def register_router(name: str, router: Router) -> None:
    _registry[name] = router


def get_router(name: str) -> Router:
    try:
        return _registry[name]
    except KeyError:
        raise KeyError(
            f"no router registered with name {name!r}; call register_router() for it "
            "before starting the worker"
        ) from None


def registered_router_names() -> list[str]:
    return list(_registry)
