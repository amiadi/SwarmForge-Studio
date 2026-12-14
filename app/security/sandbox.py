"""How a tool call actually runs: time and output limits for every tool,
and process plus kernel isolation for tools marked `isolate=True` (by
default, every tool from a pip-installed plugin).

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
worker, and they act only with the calling user's own connections.

An *isolated* tool runs in a fresh child process (`python -m
app.security.tool_runner`), one per call, so nothing in memory is shared
between calls, users or orgs. The child:
- gets a clean environment: no `SWARMFORGE_*` settings, no database URL,
  no encryption keys, no provider or connector credentials — only PATH,
  a few locale variables, the import path, and any variables explicitly
  listed in `SWARMFORGE_TOOL_ENV_PASSTHROUGH`;
- works in its own new directory, created for this call inside a
  private directory for its tenant (the org, or `personal:<user>` for a
  user without an org) and deleted after the call;
- has POSIX resource limits: memory (`SWARMFORGE_TOOL_MEMORY_MB`), CPU
  time, size of any file it writes, number of open files, no core dumps,
  and — unless the tool declares the `subprocess` permission — no new
  processes or threads;
- runs in its own process group, killed as a whole when the timeout
  passes;
- with `SWARMFORGE_TOOL_SANDBOX` = strict (the default) or best_effort,
  is locked down by the kernel before any tool code loads
  (app/security/kernel_sandbox.py): it can read only the Python runtime,
  the code it imports and a few system directories, and write only its
  own call directory — not other tenants' or other calls' directories,
  not /proc, not the worker's files or secrets. It can't open any
  network connection, except, for a tool that declares `network`, to a
  per-call proxy (app/security/egress.py) that only lets it reach public
  hosts on the platform's and its org's allowed lists.

In strict mode a host that can't enforce all of that (no Landlock or
seccomp, for example because the container runtime blocks them) gets an
error for every isolated tool call instead of a weaker sandbox. Run
`python -m app.security.sandbox_check` to see what a host supports.
This is still not a VM: a kernel bug could break it, and in-process
tools are outside it. See docs/security/tool-execution.md.
"""

import hashlib
import importlib
import json
import logging
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.security import kernel_sandbox
from app.security.egress import EgressPolicy, EgressProxy
from app.security.redaction import redact

logger = logging.getLogger(__name__)

RUNNER_MODULE = "app.security.tool_runner"
_TRUNCATION_NOTE = "\n[output truncated]"
# Variables an isolated tool always gets (not secrets). Everything else
# needs SWARMFORGE_TOOL_ENV_PASSTHROUGH.
_BASE_ENV = ("PATH", "LANG", "LC_ALL", "TZ")


UNSCOPED_TENANT = "unscoped"


def _split(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.split(",") if item.strip())


def default_workspace_root() -> str:
    return os.path.join(tempfile.gettempdir(), "swarmforge-tools")


@dataclass(frozen=True)
class ExecutionLimits:
    """Limits and context for one tool call.

    `tenant` is whose call it is: the org id, or `personal:<user id>` for
    a user without an org. Isolated calls of different tenants get
    separate private directories and their own network proxy.
    """

    timeout_seconds: float = 60.0
    max_output_chars: int = 20_000
    memory_mb: int = 1024
    env_passthrough: tuple[str, ...] = ()
    tenant: str = UNSCOPED_TENANT
    sandbox: str = "strict"  # strict | best_effort | off
    workspace_root: str = ""
    extra_read_paths: tuple[str, ...] = ()
    egress: EgressPolicy | None = None

    @classmethod
    def from_settings(
        cls,
        max_timeout_seconds: float | None = None,
        max_output_chars: int | None = None,
        tenant: str | None = None,
        allowed_hosts: list[str] | None = None,
    ) -> "ExecutionLimits":
        """The platform's limits, lowered by an org policy's caps (and
        narrowed by its `allowed_hosts`) if given."""
        from app.api.config import get_settings

        settings = get_settings()
        timeout = settings.tool_timeout_seconds
        output = settings.tool_max_output_chars
        if max_timeout_seconds is not None:
            timeout = min(timeout, max_timeout_seconds)
        if max_output_chars is not None:
            output = min(output, max_output_chars)
        ports = tuple(int(port) for port in _split(settings.tool_egress_allowed_ports))
        egress = EgressPolicy(
            platform_hosts=_split(settings.tool_egress_allowed_hosts),
            tenant_hosts=tuple(allowed_hosts) if allowed_hosts is not None else None,
            ports=ports,
            allow_private=settings.tool_egress_allow_private_networks,
        )
        return cls(
            timeout_seconds=timeout,
            max_output_chars=output,
            memory_mb=settings.tool_memory_mb,
            env_passthrough=_split(settings.tool_env_passthrough),
            tenant=tenant or UNSCOPED_TENANT,
            sandbox=settings.tool_sandbox,
            workspace_root=settings.tool_workspace_root,
            extra_read_paths=_split(settings.tool_sandbox_read_paths),
            egress=egress,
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


def _child_env(
    workdir: str, passthrough: tuple[str, ...], proxy_url: str | None = None
) -> dict[str, str]:
    env = {name: os.environ[name] for name in (*_BASE_ENV, *passthrough) if name in os.environ}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env.update(
        HOME=workdir,
        TMPDIR=workdir,
        PYTHONPATH=os.pathsep.join(path for path in sys.path if path),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONUNBUFFERED="1",
    )
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY"):
        env.pop(name, None)
        env.pop(name.lower(), None)
    if proxy_url:
        for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
            env[name] = env[name.lower()] = proxy_url
    return env


def tenant_directory(root: str, tenant: str) -> str:
    """The private directory (mode 0700) under which a tenant's tool
    calls get their working directories. Named by a hash, so an org or
    user id never appears in a path."""
    os.makedirs(root, mode=0o700, exist_ok=True)
    digest = hashlib.sha256(tenant.encode()).hexdigest()[:24]
    path = os.path.join(root, f"t-{digest}")
    os.makedirs(path, mode=0o700, exist_ok=True)
    for directory in (root, path):
        try:
            os.chmod(directory, 0o700)
        except OSError:  # pragma: no cover - not ours to change
            pass
    return path


# Readable for every sandboxed tool: the Python runtime and the system
# directories that libraries, TLS certificates and time zones live in.
_SYSTEM_READ_PATHS = (
    "/usr",
    "/lib",
    "/lib32",
    "/lib64",
    "/bin",
    "/sbin",
    "/etc/ssl",
    "/etc/ca-certificates",
    "/etc/pki",
    "/etc/localtime",
    "/dev/urandom",
    "/dev/random",
    "/dev/zero",
)


def _read_plan(root: str, extra: tuple[str, ...]) -> tuple[list[str], list[str]]:
    system = [
        sys.prefix,
        sys.base_prefix,
        sys.exec_prefix,
        sys.base_exec_prefix,
        *_SYSTEM_READ_PATHS,
        *extra,
    ]
    return kernel_sandbox.plan_read_access(system, list(sys.path), root)


_CAPABILITIES: kernel_sandbox.Capabilities | None = None


def sandbox_capabilities() -> kernel_sandbox.Capabilities:
    global _CAPABILITIES
    if _CAPABILITIES is None:
        _CAPABILITIES = kernel_sandbox.capabilities()
    return _CAPABILITIES


def _kill_group(process: subprocess.Popen) -> None:
    try:
        if hasattr(os, "killpg"):
            os.killpg(process.pid, signal.SIGKILL)
        else:  # pragma: no cover - non-POSIX
            process.kill()
    except (ProcessLookupError, PermissionError):
        pass


def _read_capped(handle: Any, limit: int) -> str:
    try:
        handle.seek(0)
        return bytes(handle.read(limit)).decode("utf-8", errors="replace")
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
    wants_network = "network" in tool.permissions
    if limits.sandbox == "strict":
        missing = sandbox_capabilities().missing_for(network=wants_network)
        if missing:
            logger.error(
                "isolated tool %r refused: this host can't sandbox it (missing: %s)",
                tool.name,
                "; ".join(missing),
            )
            return (
                f"Error: tool {tool.name!r} can't run: this server can't enforce its sandbox "
                f"(missing: {'; '.join(missing)}). An administrator can check with "
                "`python -m app.security.sandbox_check`."
            )
    root = os.path.abspath(limits.workspace_root or default_workspace_root())
    try:
        tenant_dir = tenant_directory(root, limits.tenant)
        workdir = tempfile.mkdtemp(prefix="swarmforge-tool-", dir=tenant_dir)
    except OSError as exc:
        logger.error("no working directory for tool %r: %s", tool.name, exc)
        return f"Error: tool {tool.name!r} can't run: no working directory available"

    proxy: EgressProxy | None = None
    try:
        if wants_network and limits.sandbox != "off":
            proxy = EgressProxy(limits.egress or EgressPolicy(), tenant_label=limits.tenant)
            proxy.start()
        result = _run_child(tool, arguments, limits, reference, root, tenant_dir, workdir, proxy)
    finally:
        if proxy is not None:
            proxy.stop()
        shutil.rmtree(workdir, ignore_errors=True)
    if proxy is not None and proxy.refused:
        result += "\n[network access refused: " + "; ".join(proxy.refused[:5]) + "]"
    return result


def _run_child(
    tool: Any,
    arguments: dict,
    limits: ExecutionLimits,
    reference: tuple[str, str],
    root: str,
    tenant_dir: str,
    workdir: str,
    proxy: EgressProxy | None,
) -> str:
    module_name, qualname = reference
    output_bytes = limits.max_output_chars * 4 + 4096
    sandbox: dict[str, Any] | None = None
    if limits.sandbox != "off":
        read, listing = _read_plan(root, limits.extra_read_paths)
        sandbox = {
            "mode": limits.sandbox,
            "read": read,
            "list": listing,
            "write": [workdir, "/dev/null"],
            "network": "network" in tool.permissions,
            "proxy_port": proxy.port if proxy is not None else None,
        }
    payload = {
        "module": module_name,
        "qualname": qualname,
        "arguments": arguments,
        "max_output_chars": limits.max_output_chars,
        "memory_mb": limits.memory_mb,
        "cpu_seconds": max(1, math.ceil(limits.timeout_seconds)),
        "max_file_bytes": max(output_bytes, 1024 * 1024),
        "allow_subprocess": "subprocess" in tool.permissions,
        "sandbox": sandbox,
    }
    # The result and log files have no name on disk (and live outside the
    # call's directory), so the tool can't open or swap them by path.
    with (
        tempfile.TemporaryFile(dir=tenant_dir) as result_file,
        tempfile.TemporaryFile(dir=tenant_dir) as log_file,
    ):
        process = subprocess.Popen(
            [sys.executable, "-m", RUNNER_MODULE],
            stdin=subprocess.PIPE,
            stdout=result_file,
            stderr=log_file,
            cwd=workdir,
            env=_child_env(
                workdir, limits.env_passthrough, proxy.url if proxy is not None else None
            ),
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

        raw = _read_capped(result_file, output_bytes)
        try:
            outcome = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            outcome = None
        if process.returncode != 0 or not isinstance(outcome, dict):
            stderr_tail = redact(_read_capped(log_file, 64 * 1024)[-500:].strip())
            logger.warning(
                "isolated tool %r failed: %s; stderr: %s",
                tool.name,
                _describe_exit(process.returncode),
                stderr_tail,
            )
            return f"Error: tool {tool.name!r} failed in its sandbox: " + _describe_exit(
                process.returncode
            )
    if outcome.get("sandbox_refused"):
        logger.error("isolated tool %r refused by its sandbox: %s", tool.name, outcome["error"])
        return f"Error: tool {tool.name!r} can't run: {redact(str(outcome['error']))}"
    if not outcome.get("ok"):
        return f"Error: {redact(str(outcome.get('error', 'unknown error')))}"
    result = outcome.get("result")
    return result if isinstance(result, str) else str(result)
