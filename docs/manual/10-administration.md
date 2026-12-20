# 10. Administering organizations and the system

**Status: Ready**, through the API. Each task here moves to a screen in
chapters 11 and 12 when the web interface is built.

The API's own interactive reference, with every endpoint and field, is
at `https://api.<domain>/docs`. The examples below use
`API=https://api.example.com` and a token in `$TOKEN` (chapter 6).

## Org admin tasks

### Members and roles

| Task | Call |
| --- | --- |
| List members and their roles | `GET /v1/members` |
| Invite someone | `POST /v1/members/invitations` with `{"email", "role", "given_name"?, "family_name"?}` |
| Send the invitation again | `POST /v1/members/{user_id}/invitation` |
| Change a role | `PATCH /v1/members/{user_id}` with `{"role"}` |
| Hand over the admin role (you keep editor or viewer) | `POST /v1/members/{user_id}/handover` with `{"your_role"}` |
| Remove someone | `DELETE /v1/members/{user_id}` (add `?delete_user=true` to delete their account too, only if it belongs to your org) |

The last admin can't be demoted or removed, and an email that belongs
to another org's user is refused. Every change is in the audit log.
Without a mail server, the invite call returns an `invite_link` to
pass on. Without the member-management token, these calls answer 501
(chapter 14). Details:
[Org members](../technical-reference.md#org-members-v1members).

### Swarms and runs

| Task | Call |
| --- | --- |
| Create a swarm | `POST /v1/swarms` (`editor`) |
| Edit a swarm | `PUT` or `PATCH /v1/swarms/{id}`, with `If-Match: "<version>"` so two people can't overwrite each other |
| Start a run | `POST /v1/swarms/{id}/runs` with `{"task": "..."}` (uses the org's default saved model key) |
| Follow a run live | `GET /v1/runs/{id}/events` (Server-Sent Events) |
| Read a finished run's steps | `GET /v1/runs/{id}/timeline` |

Runs that are already going keep the agents they started with; each run
records the swarm version it ran. Details:
[API / SaaS layer](../technical-reference.md#api--saas-layer-appapi).

### The org's settings

- **Model keys**: chapter 7.
- **Connectors** (GitHub, Slack bot, webhooks): chapter 7.
- **Tool policy**: `GET`, `PUT`, `DELETE /v1/security/tool-policy`
  (chapter 8).
- **Audit log**: `GET /v1/audit/events` with filters, and
  `GET /v1/audit/verify` (chapter 8). Every user can see their own
  actions with `GET /v1/me/audit/events`.

Creating a new organization is still done in Zitadel's console.

## System administrator tasks

Everything under `/v1/admin/*` needs `system_admin`, and every change
goes to the audit log without secrets.
[The admin API guide](../deployment/admin-api.md) lists every endpoint.

### The daily look

In the web interface, admin mode's **System overview** (chapter 12)
shows all of this, with the installation's use. Through the API,
`GET /v1/admin/overview` shows Zitadel, Grafana, Temporal and the
database at a glance, what needs attention, and links to each tool's
own console. `./install.sh status` on the host gives the same health
check from outside.

### Workflows (Temporal)

| Task | Call |
| --- | --- |
| Namespace health, workers, how long finished workflows are kept | `GET /v1/admin/temporal` |
| Change how long finished workflows are kept (1 to 365 days) | `PATCH /v1/admin/temporal` with `{"retention_days"}` |
| List runs, with the org each belongs to | `GET /v1/admin/workflows`, filtered with `status`, `type`, `id_prefix` or a Temporal list `query` |
| Inspect one | `GET /v1/admin/workflows/{id}` |
| Stop one cleanly | `POST /v1/admin/workflows/{id}/cancel` |
| Stop one at once | `POST /v1/admin/workflows/{id}/terminate` |
| Where it can start again from | `GET /v1/admin/workflows/{id}/reset-points` |
| Start it again from one of them | `POST /v1/admin/workflows/{id}/reset` with `{"event_id", "reason"}` |
| Pause, resume or retry a pending step | `POST /v1/admin/workflows/{id}/activities/{activity_id}` with `{"action": "pause"}`, `"unpause"` or `"reset"` (Temporal 1.28+) |
| Every schedule, with its swarm | `GET /v1/admin/temporal/schedules` |
| Fire a schedule once now | `POST /v1/admin/temporal/schedules/{id}/trigger` |

### Integrations

| Task | Call |
| --- | --- |
| Each service's app (Slack, Confluence), where it comes from, who connected it | `GET /v1/admin/integrations` |
| Set a service's app, or turn the service off for everyone | `PUT /v1/admin/integrations/{provider}` with `{"enabled", "client_id", "client_secret", "signing_secret"}` (a secret left out is kept) |
| Go back to the environment variables | `DELETE /v1/admin/integrations/{provider}` |

The app is stored encrypted with the secrets key, and
`python -m app.security.secrets_cli` re-encrypts it with the others when
keys are rotated.

Keep Temporal's retention in mind when rotating encryption keys
(chapter 8): workflow histories written under an old key can't be read
once that key is removed, so keep it until the retention period has
passed.

The Temporal UI at `https://temporal.<domain>` shows the same workflows
with their full history. Payloads show as `binary/encrypted` there,
because they're encrypted before Temporal stores them.

### Identity, email and monitoring

- Sign-in methods, Google and Microsoft sign-in, system administrators:
  chapter 6.
- The mail server for invitations: chapter 6.
- Alert recipients and paused rules: chapter 9.

### Deployment addresses

**Installation and versions** in the admin area (chapter 12; the old
`/admin/deployment` address sends the browser there) and
`GET /v1/deployment/settings` show which addresses the API trusts.
`POST /v1/deployment/domains` adds one live, only on a stack with a
Zitadel system key (today, the development stack; chapter 4). On an
installed system, addresses change by re-running the installer with new
answers.
