# The system admin API

System administrators (the `system_admin` role in the platform org, see
[the single sign-on guide](sso.md)) run the deployment through one API,
`/v1/admin/*`, instead of each tool's own console. It is what the admin
area of the web interface is built on. Every endpoint needs a system
administrator (others get 403), and every change is written to the audit
log (`/v1/audit`), without secrets.

| Area | Endpoints | What it does |
| --- | --- | --- |
| Overview | `GET /overview` | Zitadel, Grafana, Temporal and the database at a glance, what needs attention, and links to each tool's own console |
| Statistics | `GET /stats?days=&tz=` | The whole installation's use over 1 to 90 days: runs and outcomes, tokens and estimated cost, day by day in the given time zone, the busiest spaces and models, and how many organizations, users, swarms and schedules there are |
| Organizations | `GET /orgs` | Every organization (names from Zitadel's settings account), with its swarms, schedules and use in the last 30 days |
| Versions | `GET /versions` | What SwarmForge, Postgres, Temporal, Zitadel and Grafana run, next to what this release installs |
| Addresses | `GET /deployment` | The sign-in addresses the API accepts, the ones Zitadel answers on, whether one can be added live, and each tool's console |
| Sign-in (Zitadel) | `GET /identity`, `PATCH /identity/login`, `POST /identity/providers`, `DELETE /identity/providers/{id}` | Password login, self-registration, MFA, passkeys; Google and Microsoft sign-in. Turning off password login is refused while nobody could sign in another way |
| System administrators | `GET /system-admins`, `POST /system-admins`, `DELETE /system-admins/{user_id}`, `POST /system-admins/sync` | Grant or take back `system_admin` (by user id or email, platform org users only). A grant also lets the person into Grafana and the Temporal UI at once, with no installer run. You can't take it from yourself or from the last one |
| Email (Zitadel) | `GET /mail`, `PUT /mail`, `POST /mail/check`, `POST /mail/test`, `POST /mail/disable` | The mail server Zitadel sends invitations and sign-in mail with (a Gmail address and app password, or any SMTP server). `/mail/check` tries settings from this server before they're saved (sign-in only, or with `send_to` a test email), on mail ports only |
| Monitoring (Grafana) | `GET /monitoring`, `PUT /monitoring/recipients`, `PUT /monitoring/mail`, `DELETE /monitoring/mail`, `POST /monitoring/alerts/{uid}/pause`, `GET /monitoring/series/{name}` | Health of Grafana and its data sources, the alert rules and which fire, who gets the alerts (email, Slack, a webhook), how alert email goes out (SwarmForge through the system mail, given its password once with `/monitoring/mail`; Grafana's own mail as the backup), and a few charts |
| Workflows (Temporal) | `GET /temporal`, `PATCH /temporal`, `GET /workflows?status=&type=&id_prefix=&query=`, `GET /workflows/{id}`, `POST /workflows/{id}/cancel`, `POST /workflows/{id}/terminate`, `GET /workflows/{id}/reset-points`, `POST /workflows/{id}/reset`, `POST /workflows/{id}/activities/{activity_id}`, `GET /temporal/schedules`, `POST /temporal/schedules/{id}/trigger` | The server's version, namespace health, workers, what closed in 24 hours, how long finished workflows are kept; list (by state, type, id prefix or a Temporal list query), inspect, cancel or terminate runs (with the org each belongs to); start one again from a reset point (a completed workflow task, shown with the steps after it); pause, resume or retry a pending step (`{"action": "pause" \| "unpause" \| "reset"}`, Temporal server 1.28 or later); every schedule with its swarm, and run one now |
| Integrations | `GET /integrations`, `PUT /integrations/{provider}`, `DELETE /integrations/{provider}`, `GET /integrations/address`, `PUT /integrations/address` | The platform's own OAuth app for Slack and Atlassian Confluence: set it here (stored encrypted, wins over the `SWARMFORGE_SLACK_*` and `SWARMFORGE_ATLASSIAN_*` variables) or go back to the variables, and turn a service off for everyone. Secrets are never sent back. `address`: the system's address for these services (wins over `SWARMFORGE_PUBLIC_BASE_URL`; `null` goes back to it) and other return addresses (added to `SWARMFORGE_INTEGRATION_REDIRECT_ALLOWLIST`), each just `scheme://host[:port]`, with the redirect and events addresses to paste into each service |

Settings this API doesn't cover stay in each tool's own console, linked
from `GET /overview`.

## The service accounts

The API acts as two service accounts, each with a token mounted into the
API as a file and read on every call. Without a token, only the
endpoints that need it answer 501; the rest work.

- **Zitadel**: `swarmforge-admin-api`, with the instance role
  `IAM_OWNER` (instance settings need it), made by
  `python -m deploy.ensure_members_account --account admin`. Granting
  and taking back `system_admin` uses the member-management account
  (`swarmforge-members`, [the members guide](members.md)) instead.
- **Grafana**: a Grafana service account `swarmforge-admin-api` with the
  Admin role, made by `python -m deploy.ensure_grafana_access` with
  Grafana's admin password. Only when monitoring is on.

## ./install.sh

Nothing to do. On every run, after the single sign-on step, the
installer makes both accounts if they're missing, keeps tokens that
still work, and otherwise makes new ones and restarts the API once.

| Target | Where the tokens are |
| --- | --- |
| compose, Swarm | `<work dir>/admin-api/zitadel-admin.pat` and `grafana.token`, mounted read-only into the api container |
| k3s, Kubernetes | keys `zitadel-admin-api-token` and `grafana-api-token` of the chart's Secret; their ids (not the tokens) go into the Helm values, so a new token rolls the api pods |

Making the Zitadel account needs an instance admin token, like member
management: on a fresh install the installer uses the one Zitadel writes
on its first start. **On an install made before this API**, that token
has expired, so run the installer once with an instance admin's token:

```sh
ZITADEL_SEED_PAT=<instance admin token> ./install.sh
```

After that the account renews its own token.

## Helm without the installer

Either put the two tokens into `secrets.existingSecret` yourself (keys
above), or set `adminApi.configure: true`: a Job after each install and
upgrade keeps valid tokens in the Secrets `adminApi.zitadelSecretName`
and `adminApi.grafanaSecretName` (key `token`) and restarts the api pods
when one changes. To make the Zitadel account it reads
`zitadel-admin-token` (an instance admin's token) from
`secrets.existingSecret`; for Grafana it uses `grafana-admin-password`.
Set `adminApi.systemProjectId` to the "SwarmForge System" project's id
so new system administrators are let into Grafana and the Temporal UI.

## New system administrators

`POST /v1/admin/system-admins` grants the role on the main project and
on the "SwarmForge System" project together, so the new system
administrator can sign in to Grafana and the Temporal UI straight away.
Someone granted the role elsewhere (in Zitadel's console) gets the
system tools within five minutes: the API checks for that every
`SWARMFORGE_SYSTEM_ADMIN_SYNC_SECONDS` (default 300; 0 turns it off), or
at once with `POST /v1/admin/system-admins/sync`.

## Settings

| Variable | Meaning |
| --- | --- |
| `SWARMFORGE_ZITADEL_ADMIN_TOKEN_PATH` | file with the `swarmforge-admin-api` token |
| `SWARMFORGE_SYSTEM_PROJECT_ID` | the "SwarmForge System" project (set by the installer) |
| `SWARMFORGE_SYSTEM_ADMIN_SYNC_SECONDS` | how often to sync system administrators into that project (default 300) |
| `SWARMFORGE_GRAFANA_API_URL` | where the API reaches Grafana inside the stack (`http://grafana:3000`) |
| `SWARMFORGE_GRAFANA_TOKEN_PATH` | file with the Grafana service account token |
| `SWARMFORGE_GRAFANA_EMAIL_ENABLED` | `true` once Grafana has its own mail server (the installer sets both from the system mail) |
| `SWARMFORGE_ALERT_RELAY_URL` | where Grafana reaches the API to hand it alerts to email (default `http://api:8000/v1/alerts/grafana`) |
| `SWARMFORGE_TEMPORAL_NAMESPACE` | the Temporal namespace (default `default`) |

## Dev stack

The dev stack has no Grafana. For the Zitadel settings, make the token
once with an instance admin's token (`./scripts/get_admin_token.sh`):

```sh
ZITADEL_SEED_PAT=<token> python -m deploy.ensure_members_account --account admin \
    --out .swarmforge-dev/admin-api/zitadel-admin.pat --world-readable
```
