# Overview and threat model

## What is being protected

- **Credentials the platform keeps**: org connector secrets (GitHub
  tokens, Slack bot tokens and signing secrets), users' personal
  Slack/Confluence OAuth tokens, OAuth results waiting for
  confirmation, and saved model credentials (LLM keys and self-hosted
  model servers, `model_credentials`). All are encrypted at rest (see
  [Key management](key-management.md)). A run that uses a saved model
  credential carries only its id; the worker decrypts the key inside the
  activity.
- **Credentials the platform only passes through**: an LLM key or
  subscription token sent inline with a run. It travels in the Temporal
  workflow input, encrypted by the payload codec when a key ring is
  configured, and is never written to the API database.
- **Org data**: swarm definitions, run inputs and outputs, connection
  configuration, audit events. Every row carries an `org_id` and every
  query filters on the caller's org.
- **The integrity of the record**: who did what, kept in the
  [audit log](audit-log.md).

## Trust boundaries

```mermaid
flowchart LR
    caller[API caller with OIDC token] -->|HTTPS via your proxy| api[API]
    services[GitHub / Slack / webhooks] -->|signed or token-auth requests| api
    api --> pg[(Postgres)]
    api --> temporal[Temporal]
    temporal --> worker[Worker]
    worker -->|tool calls| tools[Built-in and plugin tools]
    worker -->|model calls| llm[LLM providers]
    tools --> ext[External services]
```

| Boundary | Control |
| --- | --- |
| Caller → API | Zitadel-issued JWT, verified against Zitadel's JWKS; org taken from the token; `admin` > `editor` > `viewer` roles; per-caller rate limit; refusals audited as `authz.denied` |
| Service → API (webhooks) | GitHub and Slack signature checks; generic triggers use a random token stored only as a hash; failures audited |
| Org ↔ org | Every query is scoped to the caller's org; personal connections are scoped to the user |
| Worker → tool | Org tool policy, declared tool permissions, timeouts, output caps, process isolation, and a kernel sandbox (files and network) per organization or personal user for plugin tools ([Tool execution](tool-execution.md)) |
| Data at rest | Fernet encryption for stored credentials with a rotatable key ring |
| Container → host | Non-root user, read-only root filesystem, all Linux capabilities dropped, `no-new-privileges`, PID limits (`docker-compose.yml`) |

## Threats and what addresses them

| Threat | Mitigation | Status |
| --- | --- | --- |
| Database dump leaks third-party tokens | Encryption at rest, key kept outside the database | Implemented |
| A leaked encryption key stays valid forever | Key ring with re-encryption (`secrets_cli rotate`) | Implemented |
| Tokens leak through logs or error messages | Log record redaction in API and worker; redaction of tool errors and audit details | Implemented (pattern-based, so best effort) |
| A user in one org reads another org's data | Org-scoped queries; tests for cross-org access | Implemented |
| An insider edits or deletes the record of what they did | Append-only table (Postgres trigger), per-org hash chain, verify endpoint, external anchoring of the chain head | Implemented; a database superuser can still drop the trigger, which is why anchoring matters |
| A prompt-injected agent uses a dangerous tool | Org allow/deny lists and denied permissions, checked at swarm creation, run start and in the worker | Implemented |
| A third-party tool plugin reads the worker's secrets or hangs it | Child process with a scrubbed environment, resource limits, timeout and kill | Implemented |
| A tool plugin reaches the network or the filesystem | Kernel sandbox (Landlock and seccomp): only its own call directory, and only allowed public hosts through a per-call proxy | Mitigated (Linux 6.7+; strict mode refuses where unavailable) |
| One organization's or user's tool reads another's data | Separate private directory, process and proxy per tenant and per call; no access to other calls' directories or processes | Mitigated |
| Forged webhook starts runs | Signature and token checks | Implemented (from Phase 4) |
| Clickjacking, MIME sniffing, caching of API responses | Security response headers, `Cache-Control: no-store` | Implemented |

## Known limits

- **Temporal metadata is not encrypted.** Payloads (inputs, results,
  errors) are encrypted with the key ring, but workflow ids, activity
  names, timings and the order of agent steps are visible to anyone
  with access to Temporal. Restrict access to it (its UI on port 8080
  has no login in the development compose file). With no key ring
  configured, payloads are stored in the clear; set
  `SWARMFORGE_TEMPORAL_PAYLOAD_ENCRYPTION=required` to refuse that.
- **The tool sandbox is not a virtual machine.** The kernel sandbox
  limits a plugin to its own files and to allowed public hosts, but a
  kernel vulnerability could break out of it, and built-in tools run
  inside the worker without it. Install only plugins you trust; for
  hostile code add gVisor, Firecracker or a separate container per call
  (see [Tool execution](tool-execution.md)).
- **Failed sign-ins (401) are not audited**, only authorisation
  refusals (403) of signed-in users. Zitadel keeps its own sign-in
  events.
- **Redaction is pattern-based.** It catches common token formats and
  `key=value` shapes, not every possible secret.
- **TLS is the operator's job.** The development compose file has no
  TLS and uses default passwords. Put the API behind a TLS-terminating
  proxy and set `SWARMFORGE_HSTS_MAX_AGE_SECONDS` once it is.
