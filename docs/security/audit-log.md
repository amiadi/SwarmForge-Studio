# Audit log

Security-relevant actions are written to the `audit_events` table
(`app/security/audit.py`). Each event records when it happened, who
did it (a user id, a webhook connection or the system), the org, the
action, the outcome (`success`, `denied` or `failure`), the resource,
the caller's IP address and user agent, and a details object.

Secrets are never meant to be in an event. Values under names such as
`token`, `secret`, `password` or `api_key` are replaced, and strings are
passed through the same redaction as logs.

## Recorded actions

| Action | When |
| --- | --- |
| `swarm.create` | A swarm is created, or refused by the org's tool policy |
| `swarm.update` | A swarm is edited (which fields changed, version before and after, agents added and removed, tool names; never prompts), or an edit is refused by the org's tool policy |
| `member.invite`, `member.role_change`, `member.remove`, `member.invitation_resend` | An org admin invites, re-roles or removes a member, or resends an invitation (email, role before and after; never a token or an invitation code), or the change is refused |
| `run.start` | A run is started, or refused (records the credential kind, never the credential); also **Run now** on a schedule |
| `schedule.create`, `schedule.update`, `schedule.delete` | Someone adds, changes, pauses, resumes or deletes a swarm's schedule (name, task, timing, time zone, model key id, on or paused) |
| `schedule.fire` | A schedule fires. Written by the system (actor `schedule:<id>`): `success` with the run it started, or `failure` / `denied` with why it started none (no saved model key, the last run still going, the tool policy) |
| `connection.create`, `connection.delete` | An org connector is added or removed |
| `mail_account.update`, `mail_account.delete` | An admin saves or deletes the space's mailbox for the email tools (from address, servers, how many allowed recipients, whether sending and reading are on, whether the password changed; never the password) |
| `email.send` | An agent's `email_send` call. Written by the system (actor `run:<id>`) with the agent, recipients, subject and body length (never the body): `success`, `denied` when it was refused (a recipient not on the allowed list, sending turned off) with the reason, or `failure` when the server didn't take it |
| `integration.connect_start`, `integration.connect`, `integration.disconnect` | A user starts, completes or removes a personal connection |
| `webhook.run_start` | A webhook starts a run, or fails to |
| `webhook.signature_invalid` | A GitHub or Slack request fails its signature check |
| `tool_policy.update`, `tool_policy.delete` | An admin changes the org's tool policy (before and after are recorded) |
| `api_key.create`, `api_key.revoke` | A person makes a personal API key (name, role, prefix, expiry; never the key), or a key is revoked: by its owner, by an org admin, or by the system's own rule when a member's role is lowered or they are removed (with the reason). A key revoked because Zitadel shows its owner deactivated, deleted, without a role or with a lower one has actor `system` / `zitadel-check` and that reason |
| `authz.denied` | A signed-in user, or a personal API key, calls an endpoint its role doesn't allow, or something a key may never do |
| `audit.read`, `audit.verify` | Someone reads or verifies the audit log |
| `secrets.rotate` | Stored secrets are re-encrypted (platform chain) |

## Reading it

- `GET /v1/audit/events` (org admins): newest first, with filters
  `action` (exact, or a prefix ending in `*`, such as `integration.*`),
  `actor_id`, `outcome`, `resource_type`, `resource_id`, `since`,
  `until`, and `limit`/`offset` paging. `X-Total-Count` gives the total.
- `GET /v1/me/audit/events` (any signed-in user): the events you caused,
  in any org, including your personal space.

## Tamper evidence

Every org has its own chain. Each event has a sequence number and a
SHA-256 hash over its own fields and the previous event's hash. On
Postgres, migration `0005` adds triggers that refuse `UPDATE`, `DELETE`
and `TRUNCATE` on the table. Writers take a per-org advisory lock so the
chain stays unbroken under concurrent requests.

`GET /v1/audit/verify` walks the org's chain and returns whether it is
intact, how many events it checked, and the head (`head_seq`,
`head_hash`). A changed, removed or reordered event is reported with
the first sequence number that fails.

A database superuser can still drop the trigger and rewrite the whole
chain consistently. To catch that, **record the chain head outside the
system** on a schedule, for example a daily job that calls
`/v1/audit/verify` and stores `head_seq` and `head_hash` in a separate,
write-once location. A later verify whose chain no longer contains a
recorded head proves the log was rewritten.

## If a write fails

An audit write never blocks or fails the request it describes. If it
can't be written, the API logs `AUDIT WRITE FAILED` at ERROR level with
the action and org. Alert on that message.

## Retention

Events are kept indefinitely. If you need to purge old events, export
them first together with a verify result, and treat the purge as a
reviewed change, since it means lifting the append-only trigger.
