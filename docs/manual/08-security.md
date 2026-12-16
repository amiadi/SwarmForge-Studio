# 8. Security settings

**Status: Ready.** The controls below are tested in CI. Key rotation on
an installer-made system (the steps in this chapter) hasn't been run
end to end yet.

The full write-up, including the threat model and what isn't covered,
is in [docs/security](../security/README.md). This chapter lists what
an operator sets and checks.

## Running commands inside the stack

Several checks below run inside the api or worker container:

| Target | Command prefix |
| --- | --- |
| compose | `docker exec swarmforge-api-1` (or `swarmforge-worker-1`; check the names with `docker ps`) |
| Swarm | `docker exec <container id>`, found with `docker ps --filter name=swarmforge_api` |
| k3s, Kubernetes | `kubectl -n swarmforge exec deploy/api --` (or `deploy/worker`) |

## Encryption keys

Stored model keys, connector secrets, personal connection tokens, live
run events and every payload handed to Temporal are encrypted with one
key ring. The installer generates it once and keeps it in
`secrets.json` as `swarmforge_secrets_keys`; the Helm chart reads it
from the Secret key `swarmforge-secrets-keys`. **Lose it and every
stored secret is lost**, so back up the work directory (chapter 13).

To see where things stand:

```bash
<prefix> python -m app.security.secrets_cli status
```

It prints the key fingerprints (never the keys) and, for each encrypted
column, how many values use the newest key, an older key, or none. It
exits with 1 when a value can't be decrypted, so it suits a scheduled
check.

**Rotating** (yearly, or at once if a key may have leaked): put a new
key first in the ring and keep the old one after it, restart the API
and the worker, re-encrypt with `secrets_cli rotate`, and remove the old
key only when `status` shows nothing on it and Temporal's retention
period has passed. On an installer-made system that means editing
`swarmforge_secrets_keys` in `secrets.json` to `<new key>,<old key>`
and re-running `./install.sh`. *Untested on an installed system.* The
steps, and why Temporal's retention matters:
[key management](../security/key-management.md).

## Tool policy

Org admins decide which tools their agents may use, with
`PUT /v1/security/tool-policy`: tool names allowed and refused,
permissions refused (for example `external_write`), lower timeouts and
output limits, and the hosts network tools may reach. A refused tool is
stopped when the swarm is saved, when a run starts, and again in the
worker. See [tool execution](../security/tool-execution.md#1-org-tool-policy).

The platform-wide limits are worker settings:
`SWARMFORGE_TOOL_TIMEOUT_SECONDS` (60), `SWARMFORGE_TOOL_MAX_OUTPUT_CHARS`
(20000), `SWARMFORGE_TOOL_MEMORY_MB` (1024) and
`SWARMFORGE_TOOL_EGRESS_ALLOWED_HOSTS` (`*`). An org's policy can only
narrow them.

## The tool sandbox

Tools from plugins run in a child process that the Linux kernel locks
to its own working directory (inside a private directory for each org
or personal user), with no network except a per-call HTTPS proxy to
allowed public hosts. It fails closed: in the default `strict` mode a
tool doesn't run when the kernel can't enforce the rules.

Check the worker's host:

```bash
<worker prefix> python -m app.security.sandbox_check
```

It prints what the kernel supports and exits with 1 when strict mode
can't be enforced. *Untested inside Docker's and Kubernetes' default
security profiles*: if the check fails only inside the container, see
[tool execution](../security/tool-execution.md#5-kernel-sandbox-and-tenant-separation)
before changing `SWARMFORGE_TOOL_SANDBOX`.

Built-in tools (including the Slack and Confluence tools) run inside
the worker without the kernel sandbox. Install only plugins you trust.

## The audit log

Security-relevant actions (swarms, runs, members, model keys,
connectors, policy changes, refusals, system admin changes) go to an
append-only, hash-chained log per org. Org admins read it with
`GET /v1/audit/events` and check it with `GET /v1/audit/verify`.

Two things for the operator:

- **Alert on `AUDIT WRITE FAILED`** in the logs. Grafana's "Audit log:
  writes are failing" alert does this (chapter 9).
- **Keep the chain's head outside the system**, for example a daily job
  that calls `/v1/audit/verify` and stores `head_seq` and `head_hash`
  somewhere write-once. That's what proves the log wasn't rewritten by
  someone with database access. *No such job ships with the platform.*

See [the audit log](../security/audit-log.md).

## Other settings worth knowing

| Setting | Default | When to change |
| --- | --- | --- |
| `SWARMFORGE_HSTS_MAX_AGE_SECONDS` | `0` in the code; installs set 15552000 (180 days; Helm `api.hstsMaxAgeSeconds`) | keep it above 0 whenever the API is reached only over HTTPS |
| `SWARMFORGE_TOOL_SANDBOX` | `strict` (Helm `worker.toolSandbox`) | only as [tool execution](../security/tool-execution.md) describes |
| `SWARMFORGE_TEMPORAL_PAYLOAD_ENCRYPTION` | `auto` | `required` to refuse starting without a key |
| `SWARMFORGE_RUN_EVENTS_DETAIL` | `full` (content redacted and shortened) | `metadata` on the worker to keep no content of agent steps at all |
| `SWARMFORGE_API_RATE_LIMIT_PER_MINUTE` | 300 per org | higher for busy orgs; 0 turns it off |
| `SWARMFORGE_WEBHOOK_RATE_LIMIT_PER_MINUTE` | 60 per endpoint | |

**Not yet covered:** apart from the first two, neither the installer
nor the Helm chart has a setting for these, so changing one on an installed system means
adding it to the container's environment by hand.

## Reporting a vulnerability

See [SECURITY.md](../../SECURITY.md).
