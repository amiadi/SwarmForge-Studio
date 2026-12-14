# Data inventory and data flow

## Where data lives

| Data | Where | Protection | Retention |
| --- | --- | --- | --- |
| Swarm definitions (agents, prompts, tool names) | Postgres `swarm_definitions` | Org-scoped | Until deleted by the operator |
| Run records (task, status, result) | Postgres `runs` | Org-scoped | Until deleted by the operator |
| Run inputs and outputs (task, agent outputs, an inline LLM credential if one was sent) | Temporal workflow history | Encrypted payloads (Fernet, key ring) when a key is configured; access to Temporal | Temporal namespace retention |
| Saved model credentials (LLM keys, self-hosted server addresses) | Postgres `model_credentials` | Key in `encrypted_secret` (Fernet, key ring), org-scoped, admin-only changes, audited | Until deleted |
| Live run events (model replies, tool arguments and results, agent outputs) | Postgres `run_events` | Redacted and cut to `SWARMFORGE_RUN_EVENT_MAX_CHARS`, or content-free with `SWARMFORGE_RUN_EVENTS_DETAIL=metadata`; payload encrypted (Fernet, key ring); org-scoped, readable by whoever can read the run | As long as the run |
| Org connector secrets | Postgres `connections.encrypted_secret` | Fernet, key ring | Until the connection is deleted |
| Generic webhook trigger token | Postgres `connections.token_hash` | SHA-256 only, raw token shown once | Until deleted |
| Personal OAuth tokens | Postgres `user_connections.encrypted_tokens` | Fernet, key ring | Until the user disconnects |
| Pending OAuth results | Postgres `oauth_states.pending_result` | Fernet, single use, short-lived | Until confirmed or expired |
| Personal updates inbox | Postgres `integration_updates` | Scoped to the user | Until deleted |
| Org tool policy | Postgres `org_tool_policies` | Admin-only changes, audited | Until changed |
| Audit events | Postgres `audit_events` | Append-only trigger, hash chain | Indefinite; see [Audit log](audit-log.md) |
| Users, orgs, roles, passwords | Zitadel | Zitadel's own controls | Zitadel's settings |
| Application logs | stdout of the API and worker containers | Secret redaction | Your log pipeline |

Retention and deletion are not automated in this phase. An operator who
needs a retention period has to enforce it (for the audit log, by
archiving older events together with their chain head before removing
them, which requires dropping the append-only trigger temporarily as a
recorded, reviewed change).

## Data flow of a run

```mermaid
sequenceDiagram
    participant C as Caller
    participant A as API
    participant P as Postgres
    participant T as Temporal
    participant W as Worker
    participant L as LLM provider
    participant X as Tool / external service
    C->>A: POST /v1/swarms/{id}/runs (task, saved credential id or inline credential)
    A->>P: load swarm, org tool policy
    A->>P: record run, audit "run.start" (no credential)
    A->>T: start workflow, encrypted (task, credential id or inline credential, policy snapshot)
    T->>W: activity: run agent step
    W->>P: read and decrypt the saved credential (if the run uses one)
    W->>L: model call with the run's credential
    W->>X: tool call (policy-checked, time-limited, sandboxed per tenant for plugins)
    W->>T: step output
    T->>A: result (polled or streamed)
    A->>C: run status and result
```

A saved model credential goes from Postgres to the worker and to the
provider; only its id goes through Temporal. An inline credential goes
from the caller to Temporal (encrypted) to the worker and to the
provider, and is not stored in Postgres. Neither is written to the audit
log or logged.

## Sub-processors

SwarmForge Studio sends data only to the services a deployment
configures: the LLM providers chosen per agent, and the services an org
or user connects (GitHub, Slack, Confluence, webhook URLs). Each is a
sub-processor of the operator, not of the SwarmForge project.
