"""`python -m app.security.sandbox_check`: what this host can enforce for
isolated tool calls, and whether the configured mode will work.

Run it inside the worker's container (the container runtime's own
seccomp profile can block what the kernel otherwise supports). Exits 1
when `SWARMFORGE_TOOL_SANDBOX=strict` and isolated tools would be
refused, so it can serve as a deployment check.
"""

import os
import sys

from app.api.config import get_settings
from app.security import kernel_sandbox
from app.security.sandbox import default_workspace_root


def report() -> tuple[list[str], bool]:
    settings = get_settings()
    caps = kernel_sandbox.capabilities()
    lines = [
        f"sandbox mode:          {settings.tool_sandbox}",
        f"landlock ABI:          {caps.landlock_abi or 'not available'}",
        f"  filesystem rules:    {'yes' if caps.filesystem else 'no'}",
        f"  network rules:       {'yes' if caps.network else 'no (needs Linux 6.7+)'}",
        f"  signal scoping:      {'yes' if caps.landlock_abi >= 6 else 'no (seccomp covers it)'}",
        f"seccomp:               {'yes' if caps.seccomp else 'no'}",
        f"workspace root:        {settings.tool_workspace_root or default_workspace_root()}",
        f"egress hosts:          {settings.tool_egress_allowed_hosts}",
        f"egress ports:          {settings.tool_egress_allowed_ports}",
        "private networks:      "
        + ("allowed" if settings.tool_egress_allow_private_networks else "refused"),
    ]
    ok = True
    if settings.tool_sandbox == "strict":
        missing = caps.missing_for(network=False)
        missing_network = caps.missing_for(network=True)
        if missing:
            ok = False
            lines.append("RESULT: isolated tools will be REFUSED: missing " + "; ".join(missing))
        elif missing_network != missing:
            lines.append(
                "RESULT: isolated tools run; tools that need the network will be refused: "
                "missing " + "; ".join(missing_network)
            )
        else:
            lines.append("RESULT: full isolation available")
    elif settings.tool_sandbox == "best_effort":
        missing = caps.missing_for(network=True)
        lines.append(
            "RESULT: best effort; missing " + "; ".join(missing)
            if missing
            else "RESULT: full isolation available"
        )
    else:
        lines.append("RESULT: kernel sandbox is OFF (process limits only)")
    if hasattr(os, "getuid") and os.getuid() == 0:
        lines.append("note: running as root; run the worker as an unprivileged user")
    return lines, ok


def main() -> int:
    lines, ok = report()
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
