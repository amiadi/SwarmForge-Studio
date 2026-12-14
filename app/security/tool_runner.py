"""Child-process side of an isolated tool call (app/security/sandbox.py).

Reads one JSON request on stdin, applies resource limits and the kernel
sandbox (app/security/kernel_sandbox.py) to itself *before* importing
any tool code, imports the handler by module and
qualified name, calls it, and writes `{"ok": true, "result": ...}` or
`{"ok": false, "error": ...}` as the only thing on its original stdout.
Anything the tool itself prints goes to stderr instead, so it can't
corrupt or forge that result.
"""

import importlib
import json
import os
import sys
from typing import Any


def _apply_limits(request: dict[str, Any]) -> None:
    try:
        import resource
    except ImportError:  # pragma: no cover - non-POSIX: no limits available
        return

    def _set(limit: int, value: int) -> None:
        try:
            _soft, hard = resource.getrlimit(limit)
            if hard != resource.RLIM_INFINITY:
                value = min(value, hard)
            resource.setrlimit(limit, (value, value))
        except (ValueError, OSError):  # pragma: no cover - platform refuses this one
            pass

    _set(resource.RLIMIT_AS, int(request["memory_mb"]) * 1024 * 1024)
    _set(resource.RLIMIT_CPU, int(request["cpu_seconds"]))
    _set(resource.RLIMIT_FSIZE, int(request["max_file_bytes"]))
    _set(resource.RLIMIT_NOFILE, 256)
    _set(resource.RLIMIT_CORE, 0)
    if not request.get("allow_subprocess") and hasattr(resource, "RLIMIT_NPROC"):
        _set(resource.RLIMIT_NPROC, 0)


def _apply_sandbox(request: dict[str, Any]) -> str | None:
    """Locks this process down as the request says. Returns why the tool
    must not run (strict mode with something missing), else None."""
    sandbox = request.get("sandbox")
    if not sandbox:
        return None
    from app.security import kernel_sandbox

    applied = kernel_sandbox.apply(
        read_paths=list(sandbox["read"]),
        list_paths=list(sandbox.get("list") or []),
        write_paths=list(sandbox["write"]),
        allow_network=bool(sandbox.get("network")),
        proxy_port=sandbox.get("proxy_port"),
        allow_subprocess=bool(request.get("allow_subprocess")),
    )
    missing = []
    if not applied.no_new_privs:
        missing.append("no_new_privs")
    if not applied.filesystem:
        missing.append("filesystem rules")
    if not applied.seccomp:
        missing.append("seccomp filter")
    if sandbox.get("network") and not applied.network:
        missing.append("network rules")
    if missing:
        detail = "; ".join(applied.errors) or "unavailable"
        message = f"sandbox incomplete ({', '.join(missing)}): {detail}"
        if sandbox.get("mode") == "strict":
            return message
        print(f"swarmforge sandbox (best effort): {message}", file=sys.stderr)
    return None


def _resolve(module_name: str, qualname: str) -> Any:
    target: Any = importlib.import_module(module_name)
    for part in qualname.split("."):
        target = getattr(target, part)
    return target


def main() -> int:
    request = json.loads(sys.stdin.read())
    _apply_limits(request)
    refusal = _apply_sandbox(request)
    if refusal is not None:
        sys.stdout.write(json.dumps({"ok": False, "sandbox_refused": True, "error": refusal}))
        return 0

    # Keep the real stdout for the result only; the tool's own prints go
    # to stderr.
    result_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr

    try:
        handler = _resolve(request["module"], request["qualname"])
        result = handler(request["arguments"])
        text = result if isinstance(result, str) else str(result)
        limit = int(request["max_output_chars"])
        if len(text) > limit:
            text = text[:limit] + "\n[output truncated]"
        outcome: dict[str, Any] = {"ok": True, "result": text}
    except BaseException as exc:  # reported back, not raised
        outcome = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    with os.fdopen(result_fd, "w", encoding="utf-8") as out:
        out.write(json.dumps(outcome))
    return 0


if __name__ == "__main__":
    sys.exit(main())
