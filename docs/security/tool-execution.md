# Tool execution

Agents call tools, and a tool can read data, write to external services
or run code. Phase 5 adds four layers of control. Each is configurable,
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
  "max_output_chars": 10000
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

### What isolation doesn't do

The child runs as the same user as the worker and can reach the
network and any file that user can read outside its working directory.
It stops accidental leaks and runaway resource use, not a malicious
plugin. Only install plugins you trust. For untrusted code, run the
worker with a network policy that allows only the services it needs, or
run tools in a stronger sandbox (gVisor, Firecracker, a separate
container per call). The `ExecutionLimits` and `execute_tool` seam in
`app/security/sandbox.py` is where such a backend would plug in.

The process-count limit doesn't apply to the root user. The provided
container image runs as an unprivileged user, so it does there.
