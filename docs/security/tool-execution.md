# Tool execution

Agents call tools, and a tool can read data, write to external services
or run code. Phase 5 adds five layers of control. Each is configurable,
and each fails closed.

## 1. Org tool policy

An org admin sets a policy with `PUT /v1/security/tool-policy`
(anyone in the org can read it with `GET`, and `DELETE` removes it):

```json
{
  "allowed_tools": ["calc_*", "slack_search_messages", "slack_read_*"],
  "denied_tools": ["shell_*"],
  "denied_permissions": ["external_write"],
  "max_timeout_seconds": 30,
  "max_output_chars": 10000,
  "allowed_hosts": ["api.example.com", "*.example.org"]
}
```

- `allowed_tools`: name patterns (`*` and `?` wildcards). When set, only
  matching tools may be used. `null` means any tool.
- `denied_tools`: name patterns that are always refused, even if also
  allowed.
- `denied_permissions`: tools that declare any of these permissions are
  refused (see below).
- `max_timeout_seconds`, `max_output_chars`: lower the platform's
  limits for this org. They can't raise them.
- `allowed_hosts`: the only hosts this org's sandboxed tools that
  declare `network` may reach (see section 5). An exact name,
  `*.example.org` for its subdomains, or `*`. `null` adds no limit of
  its own, `[]` blocks all of them. It narrows the platform's list and
  can't widen it.

A user without an organization has a personal workspace, and the same
policy endpoints apply to it.

The policy is checked three times:

1. **Creating a swarm**: a swarm whose agents name a refused tool is
   rejected with 403 and the refusal is audited. `connected:slack` is
   refused only if none of Slack's tools would be allowed.
2. **Starting a run**: checked again, in case the policy changed after
   the swarm was created. The policy in force is copied into the run, so
   a change mid-run doesn't alter a run already under way.
3. **In the worker**, after tool names are resolved: a tool the swarm
   named directly and isn't allowed fails the run without retries. A
   tool that only came in through `connected:*` or `connected:<service>`
   and isn't allowed is silently left out.

## 2. Declared permissions

A `ToolSpec` can declare what it needs, in `permissions`:

| Permission | Meaning |
| --- | --- |
| `network` | Makes network requests |
| `credentials` | Uses a stored credential |
| `external_write` | Changes something outside the platform (posts, creates, updates) |
| `filesystem_read`, `filesystem_write` | Reads or writes local files |
| `subprocess` | Starts other processes |

Built-in Slack and Confluence tools declare `network` and `credentials`,
and their writing tools (`slack_post_message`,
`confluence_create_page`, `confluence_update_page`) add
`external_write`. A plugin should declare what its tools need, so a
policy can refuse them. A tool that declares nothing is treated as
needing nothing, so a policy that must be strict should use
`allowed_tools` rather than rely on declarations alone.

## 3. Limits for every tool call

| Setting | Default | Meaning |
| --- | --- | --- |
| `SWARMFORGE_TOOL_TIMEOUT_SECONDS` | 60 | A call that runs longer returns an error to the agent |
| `SWARMFORGE_TOOL_MAX_OUTPUT_CHARS` | 20000 | Longer output is cut and marked `[output truncated]` |

Errors raised by a tool are redacted before the agent (and therefore
the model provider) sees them.

An in-process tool that times out can't be force-stopped; its thread
is abandoned and the run moves on. Long-running or untrusted tools
should be isolated.

## 4. Process isolation for plugin tools

Tools from pip-installed plugins (`swarmforge.tools` entry points) run
in a separate Python process by default
(`SWARMFORGE_PLUGIN_TOOL_ISOLATION=subprocess`; set `in_process` to opt
out). A built-in tool can opt in with `isolate=True`.

The child process gets:

- **A scrubbed environment**: only `PATH`, locale and time zone
  variables, plus any names listed in `SWARMFORGE_TOOL_ENV_PASSTHROUGH`.
  Secrets keys, database URLs and provider keys in the worker's
  environment are not visible.
- **A private temporary working directory** as its current directory,
  `HOME` and `TMPDIR`, deleted afterwards.
- **Resource limits**: address space (`SWARMFORGE_TOOL_MEMORY_MB`,
  default 1024), CPU time (the timeout), file size, open files, no core
  dumps, and no new processes unless the tool declares `subprocess`.
- **A hard timeout**: the whole process group is killed.

The handler must be a module-level function, since the child imports it
by name. A plugin tool whose handler isn't (a lambda, a closure) is
still registered, with a warning, and fails when called.

## 5. Kernel sandbox and tenant separation

Every isolated tool call is also locked down by the Linux kernel, in
the child process, before any tool code is imported
(`app/security/kernel_sandbox.py`). No root, extra packages or special
container privileges are needed: it uses
[Landlock](https://docs.kernel.org/userspace-api/landlock.html) and a
seccomp filter, which an unprivileged process can apply to itself.

**Tenants.** Every run carries its tenant: the swarm's organization, or
`personal:<user id>` for a user who isn't in an organization. Each
tenant has its own private directory (mode 0700, named by a hash so no
id appears in a path) under `SWARMFORGE_TOOL_WORKSPACE_ROOT`, and each
call gets a new working directory inside it, deleted when the call
ends. Each call is a new process, so nothing in memory is shared
between calls, users or organizations, and each call that needs the
network gets its own proxy with its own tenant's rules.

**Files.** A sandboxed tool can:

- read the Python runtime, system libraries, TLS certificates and time
  zones (`/usr`, `/lib`, `/etc/ssl` and similar);
- read the code it imports: directories and Python files on the import
  path. Other files next to the code, such as a `.env` file, are not
  readable;
- read and write its own working directory, and nothing else.

It can't read or list another tenant's directory, another call's
directory (even one of the same organization), the worker's files,
mounted secrets, `/tmp`, or `/proc`, so it can't read the worker's
environment or memory. Paths that contain the workspace root are never
granted whole, so even a misconfigured workspace root inside the code
directory doesn't expose other tenants. `SWARMFORGE_TOOL_SANDBOX_READ_PATHS`
adds readable paths (comma-separated) if a plugin needs data files
elsewhere.

**Processes.** The sandbox also blocks `ptrace` and reading other
processes' memory, signals to any process outside the call's own
sandbox, `io_uring`, and, unless the tool declares `subprocess`,
starting new processes or threads. `no_new_privs` is set, so a setuid
program can't regain privileges.

**Network.** A tool that doesn't declare `network` can't create any
socket at all: no TCP, UDP, raw, netlink or UNIX sockets. A tool that
declares `network` can open TCP connections only to a proxy that the
worker starts for that one call (`app/security/egress.py`); its
`HTTPS_PROXY` points there, which common HTTP libraries follow. The
proxy:

- supports HTTPS only (CONNECT). The traffic stays end-to-end encrypted;
  the proxy sees only the host name;
- allows a host only if it's on the platform's list
  (`SWARMFORGE_TOOL_EGRESS_ALLOWED_HOSTS`, default `*`) and on the
  organization's `allowed_hosts`, if it set one, and only on
  `SWARMFORGE_TOOL_EGRESS_ALLOWED_PORTS` (default `443`);
- refuses any host that resolves to a private, loopback, link-local
  (including the cloud metadata address 169.254.169.254), multicast or
  reserved address, so tools can't reach the database, Temporal, the
  API, other internal services or other tenants' systems.
  `SWARMFORGE_TOOL_EGRESS_ALLOW_PRIVATE_NETWORKS=true` allows private
  ranges (for internal APIs), never loopback or link-local;
- connects to the address it checked, so changing DNS answers between
  the check and the connection (DNS rebinding) doesn't help;
- reports refusals back to the agent and logs them with the tenant.

UDP is blocked, so tools can't do their own DNS lookups; the proxy
resolves names.

**Modes** (`SWARMFORGE_TOOL_SANDBOX`):

| Mode | Behaviour |
| --- | --- |
| `strict` (default) | Isolated tools run only if the host can enforce all of the above; otherwise every isolated call fails with an error saying what's missing. Plugin tools are always isolated, even with `SWARMFORGE_PLUGIN_TOOL_ISOLATION=in_process`. |
| `best_effort` | Applies whatever the kernel offers and logs what's missing. |
| `off` | Only the process limits from section 4, as before. Not recommended with more than one tenant. |

**Requirements.** Linux 5.13 or later for the file rules, 6.7 or later
for the network rules (needed by tools that declare `network` in strict
mode), on x86_64 or arm64. The container runtime's own seccomp profile
must allow the `landlock_*` and `seccomp` system calls. To check a
host, run this inside the worker:

```sh
python -m app.security.sandbox_check
```

It prints what the kernel supports and exits with status 1 if strict
mode would refuse isolated tools. The worker logs the same summary at
startup.

## What isolation doesn't do

- **In-process tools aren't sandboxed.** Built-in tools and the
  Slack and Confluence tools run inside the worker. They're part of the
  product and act only with the calling user's own connection, but
  they're not behind this sandbox. Keep plugins isolated.
- **It's not a virtual machine.** A kernel vulnerability could let code
  escape the sandbox. For hostile code, also run tools under gVisor,
  Kata or Firecracker, or in a separate container per call. The
  `ExecutionLimits` and `execute_tool` seam in `app/security/sandbox.py`
  is where such a backend would plug in.
- **The proxy port is the one way out.** Landlock allows connections to
  the proxy's port number on any address. Another host listening on
  that same randomly chosen port could in principle be reached; a
  network policy on the worker (allow only Postgres, Temporal and the
  internet) closes this.
- **What a tool sends to an allowed host isn't inspected.** Allowing a
  host lets a tool send it any data the tool was given. Keep
  `allowed_hosts` narrow for tools that see sensitive data.
- **Older kernels.** Before Linux 6.7 (Landlock ABI 4), network rules
  aren't available; strict mode then refuses tools that declare
  `network`, and best-effort mode lets them connect anywhere over TCP.
  Before 6.12 (ABI 6), signal isolation for tools that declare
  `subprocess` isn't enforced.

The process-count limit doesn't apply to the root user. The provided
container image runs as an unprivileged user, so it does there.
