"""How a tool call actually runs: time and output limits for every tool,
and process isolation for tools marked `isolate=True` (by default, every
tool from a pip-installed plugin).

What this gives, stated plainly:

Every tool call, in or out of process:
- a wall-clock timeout (`SWARMFORGE_TOOL_TIMEOUT_SECONDS`, lowered by an
  org's tool policy). The model gets an error instead of the run hanging.
- a cap on how much text the result can feed back to the model.
- errors are redacted (app/security/redaction.py) before the model, the
  logs, or the run record see them.

An *in-process* tool (built-in and connected-service tools, and any tool
registered directly in the worker) runs on a separate thread so the
timeout can be enforced — but Python can't kill a thread, so a timed-out
call keeps running in the background until it returns on its own. These
tools are trusted code shipped with, or deliberately added to, the
worker.

An *isolated* tool runs in a fresh child process (`python -m
app.security.tool_runner`) that:
- gets a clean environment: no `SWARMFORGE_*` settings, no database URL,
  no encryption keys, no provider or connector credentials — only PATH,
  a few locale variables, the import path, and any variables explicitly
  listed in `SWARMFORGE_TOOL_ENV_PASSTHROUGH`;
- starts in an empty, private temporary directory that is deleted after
  the call;
- has POSIX resource limits: memory (`SWARMFORGE_TOOL_MEMORY_MB`), CPU
  time, size of any file it writes, number of open files, no core dumps,
  and — unless the tool declares the `subprocess` permission — no new
  processes or threads;
- runs in its own process group, killed as a whole when the timeout
  passes.

What it does NOT give: network isolation (an isolated tool can still
open connections), filesystem isolation (it can read any file the
worker's OS user can read), or a security boundary against a determined
attacker with code execution (no seccomp, namespaces or VM). For that,
run the worker itself in a locked-down container — docker-compose.yml's
worker service shows the settings — and treat third-party tool packages
as code you've reviewed. See docs/security/tool-execution.md.
"""

import importlib
import json
import logging
import math
import os
import signal
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.security.redaction import redact

logger = logging.getLogger(__name__)

RUNNER_MODULE = "app.security.tool_runner"
_TRUNCATION_NOTE = "\n[output truncated]"
# Variables an isolated tool always gets (not secrets). Everything else
# needs SWARMFORGE_TOOL_ENV_PASSTHROUGH.
_BASE_ENV = ("PATH", "LANG", "LC_ALL", "TZ")


@dataclass(frozen=True)
class ExecutionLimits:
    timeout_seconds: float = 60.0
    max_output_chars: int = 20_000
    memory_mb: int = 1024
    env_passthrough: tuple[str, ...] = ()

    @classmethod
    def from_settings(
        cls,
        max_timeout_seconds: float | None = None,
        max_output_chars: int | None = None,
    ) -> "ExecutionLimits":
        """The platform's limits, lowered by an org policy's caps if given."""
        from app.api.config import get_settings

        settings = get_settings()
        timeout = settings.tool_timeout_seconds
        output = settings.tool_max_output_chars
        if max_timeout_seconds is not None:
            timeout = min(timeout, max_timeout_seconds)
        if max_output_chars is not None:
            output = min(output, max_output_chars)
        passthrough = tuple(
            name.strip() for name in settings.tool_env_passthrough.split(",") if name.strip()
        )
        return cls(
            timeout_seconds=timeout,
            max_output_chars=output,
            memory_mb=settings.tool_memory_mb,
            env_passthrough=passthrough,
        )


def handler_reference(handler: Callable[..., Any]) -> tuple[str, str] | None:
    """(module, qualified name) that imports back to exactly `handler`,
    or None if it can't be (a lambda, a closure, something in __main__) —
    which means it can't run in a separate process.
    """
    module_name = getattr(handler, "__module__", None)
    qualname = getattr(handler, "__qualname__", None)
    if not module_name or not qualname or "<" in qualname or module_name == "__main__":
        return None
    try:
        target: Any = importlib.import_module(module_name)
        for part in qualname.split("."):
            target = getattr(target, part)
    except Exception:
        return None
    return (module_name, qualname) if target is handler else None


def _cap(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + _TRUNCATION_NOTE


def execute_tool(tool: Any, arguments: dict, limits: ExecutionLimits | None = None) -> str:
    """Runs one tool call under `limits` and returns what to feed back to
    the model — the tool's result, or a short "Error: ..." line. Never
    raises for a tool's own failure, the same contract the tool-calling
    loop (app/agents/turn.py) always had.
    """
    limits = limits or ExecutionLimits.from_settings()
    if tool.isolate:
        result = _run_isolated(tool, arguments, limits)
    else:
        result = _run_in_thread(tool, arguments, limits)
    return _cap(result, limits.max_output_chars)


def _run_in_thread(tool: Any, arguments: dict, limits: ExecutionLimits) -> str:
    outcome: dict[str, Any] = {}

    def _target() -> None:
        try:
            outcome["result"] = tool.handler(arguments)
        except BaseException as exc:  # reported to the model, like before
            outcome["error"] = exc

    thread = threading.Thread(target=_target, name=f"swarmforge-tool-{tool.name}", daemon=True)
    thread.start()
    thread.join(limits.timeout_seconds)
    if thread.is_alive():
        logger.warning("tool %r timed out after %ss", tool.name, limits.timeout_seconds)
        return f"Error: tool {tool.name!r} timed out after {limits.timeout_seconds:g}s"
    if "error" in outcome:
        exc = outcome["error"]
        logger.warning("tool %r failed: %s", tool.name, exc, exc_info=exc)
        return f"Error: {redact(str(exc))}"
    result = outcome.get("result")
    return result if isinstance(result, str) else str(result)


def _child_env(workdir: str, passthrough: tuple[str, ...]) -> dict[str, str]:
    env = {name: os.environ[name] for name in (*_BASE_ENV, *passthrough) if name in os.environ}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env.update(
        HOME=workdir,
        TMPDIR=workdir,
        PYTHONPATH=os.pathsep.join(path for path in sys.path if path),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONUNBUFFERED="1",
    )
    return env


def _kill_group(process: subprocess.Popen) -> None:
    try:
        if hasattr(os, "killpg"):
            os.killpg(process.pid, signal.SIGKILL)
        else:  # pragma: no cover - non-POSIX
            process.kill()
    except (ProcessLookupError, PermissionError):
        pass


def _read_capped(path: str, limit: int) -> str:
    try:
        with open(path, "rb") as handle:
            return handle.read(limit).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _describe_exit(returncode: int) -> str:
    if returncode < 0:
        try:
            name = signal.Signals(-returncode).name
        except ValueError:
            name = f"signal {-returncode}"
        hints = {
            "SIGXCPU": "it used up its CPU time limit",
            "SIGXFSZ": "it wrote more output than allowed",
            "SIGKILL": "it was killed (likely out of memory)",
            "SIGSEGV": "it crashed",
        }
        return hints.get(name, f"it was stopped by {name}")
    return f"it exited with status {returncode}"


def _run_isolated(tool: Any, arguments: dict, limits: ExecutionLimits) -> str:
    reference = handler_reference(tool.handler)
    if reference is None:
        return (
            f"Error: tool {tool.name!r} must run isolated, but its handler isn't a "
            "module-level function that can be imported by name"
        )
    module_name, qualname = reference
    output_bytes = limits.max_output_chars * 4 + 4096
    payload = {
        "module": module_name,
        "qualname": qualname,
        "arguments": arguments,
        "max_output_chars": limits.max_output_chars,
        "memory_mb": limits.memory_mb,
        "cpu_seconds": max(1, math.ceil(limits.timeout_seconds)),
        "max_file_bytes": max(output_bytes, 1024 * 1024),
        "allow_subprocess": "subprocess" in tool.permissions,
    }
    with tempfile.TemporaryDirectory(prefix="swarmforge-tool-") as workdir:
        result_path = os.path.join(workdir, ".swarmforge-result")
        log_path = os.path.join(workdir, ".swarmforge-stderr")
        with open(result_path, "wb") as result_file, open(log_path, "wb") as log_file:
            process = subprocess.Popen(
                [sys.executable, "-m", RUNNER_MODULE],
                stdin=subprocess.PIPE,
                stdout=result_file,
                stderr=log_file,
                cwd=workdir,
                env=_child_env(workdir, limits.env_passthrough),
                start_new_session=True,
            )
            try:
                process.communicate(json.dumps(payload).encode(), timeout=limits.timeout_seconds)
            except subprocess.TimeoutExpired:
                _kill_group(process)
                process.wait()
                logger.warning(
                    "isolated tool %r timed out after %ss", tool.name, limits.timeout_seconds
                )
                return f"Error: tool {tool.name!r} timed out after {limits.timeout_seconds:g}s"
            finally:
                if process.poll() is None:  # pragma: no cover - defensive
                    _kill_group(process)
                    process.wait()
            # Anything the tool started in the background goes with it.
            _kill_group(process)

        raw = _read_capped(result_path, output_bytes)
        try:
            outcome = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            outcome = None
        if process.returncode != 0 or not isinstance(outcome, dict):
            stderr_tail = redact(_read_capped(log_path, 64 * 1024)[-500:].strip())
            logger.warning(
                "isolated tool %r failed: %s; stderr: %s",
                tool.name,
                _describe_exit(process.returncode),
                stderr_tail,
            )
            return f"Error: tool {tool.name!r} failed in its sandbox: " + _describe_exit(
                process.returncode
            )
        if not outcome.get("ok"):
            return f"Error: {redact(str(outcome.get('error', 'unknown error')))}"
        result = outcome.get("result")
        return result if isinstance(result, str) else str(result)
