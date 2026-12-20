# 6. Identity, sign-in and access

**Status: Ready**, through the API. The screens for these settings come
with the admin area (chapter 12).

SwarmForge never handles passwords. [Zitadel](https://zitadel.com),
running inside the stack, signs people in and issues the tokens; the
API checks each token and reads the person's organization and roles
from it.

## What the installer sets up in Zitadel

| Item | Name | Purpose |
| --- | --- | --- |
| Platform organization | "SwarmForge Platform" | the org the installer's seed creates; `system_admin` counts only here |
| Main project | "SwarmForge Studio API" | holds the roles `admin`, `editor`, `viewer` and `system_admin` |
| System project | "SwarmForge System" | the Grafana and Temporal UI applications; signs in only system administrators |
| First admin | the email you gave | org `admin` and system administrator |
| Service accounts | `swarmforge-members`, `swarmforge-admin-api` | used by the API for member management and the system admin API (chapter 13 covers their tokens) |

Every customer organization is a Zitadel organization of its own.
Organizations can't see each other's swarms, runs or settings; asking
for another org's item by id answers 404, as if it didn't exist.

## Roles

| Role | Can |
| --- | --- |
| `viewer` | read the swarms they reach and their runs, connectors (without secrets), saved model keys (without keys) and tool policy |
| `editor` | also create swarms, edit and run the swarms they reach, add connectors |
| `admin` | also manage members, save and delete model keys, delete connectors, set the tool policy, read and verify the audit log |
| `system_admin` | run the deployment: admin mode in the web interface (`/app/system`), `/v1/admin/*`, `/v1/deployment/*`, Grafana, the Temporal UI |

Each org role includes the ones below it. `system_admin` is separate:
it counts only when granted in the platform org
(`SWARMFORGE_PLATFORM_ORG_ID`, set by the installer), an org admin
can't change or remove a system administrator, and the last system
administrator can't be removed.

A user who belongs to no organization signs in to a personal space:
their own swarms, runs, model keys, connections and tool policy, and no
members.

A role change reaches a person with their next token. A token they
already hold keeps its old roles until it expires or they sign in
again.

## Teams and access to each swarm

The org role says the most a person may ever do. Which swarms they
reach, and how far, is set on each swarm.

### Levels on a swarm

| Level | Can |
| --- | --- |
| `view` | see the swarm, its schedules and its runs' results |
| `run` | also start runs, stop their own runs, and add and change their own schedules |
| `edit` | also change the agents, stop anyone's run, change anyone's schedule, and read every run's full trace |
| `own` | also choose who reaches the swarm, its owner team and its sponsor, and delete it |

A person's level is the highest one any of these gives them, capped by
their role: a `viewer` goes no higher than `run`; an `editor` or an
`admin` can reach `own`.

- **A grant**: to them, to a team they're in, or to the whole org.
  A grant can end on a date; after that it counts for nothing.
- **The sponsor**: the person answerable for the swarm. They own it.
- **The owner team**: its members get `edit`, its maintainers `own`.
- **The org**: on a swarm shared with the org, everyone gets its org
  level (`view`, `run`, `edit`, or `by_role`: `viewer` gets `view`,
  `editor` gets `edit`, `admin` gets `own`).
- **The admin role**: an org admin owns every swarm that isn't restricted.

### Who sees a swarm

| Visibility | Who reaches it |
| --- | --- |
| `private` | its sponsor, its owner team, grants, and org admins. New swarms start here, with their maker as sponsor |
| `org` | everyone in the org at its org level, plus the above |
| `restricted` | only grants and the sponsor. The owner team, the org level and the admin role don't count |

An org admin can still open a restricted swarm with **Join**
(`POST /v1/swarms/{id}/access/join`). They type a reason, they get a
grant at `own`, and the audit log records it as
`swarm.access.admin_join`.

Someone who doesn't reach a swarm gets 404, as if it weren't there.
Someone who reaches it at too low a level gets 403, and the audit log
records `authz.denied` with `swarm:<level>`.

Swarms made before teams keep working as before: they are shared with
the org at `by_role`. One thing changed: deleting a swarm needs `own`,
so on those swarms an `editor` can no longer delete; an `admin` can.

In a personal space you own all your swarms. A personal API key there
keeps the reach of its role.

### Run traces

A run's full trace (its timeline and step events) shows to people at
`edit` or above and to whoever started the run. Others see the run's
status and result only: `GET /v1/runs/{id}/timeline` answers 403, the
live stream sends only the run's own updates, and `trace_visible` is
false.

### Schedules

A schedule runs as the person who made it. Each time it fires, the
system checks with Zitadel that this person may still run the swarm.
If they were deactivated or removed, have no role, or no longer reach
the swarm at `run`, the schedule is paused here and in Temporal, and
the audit log records `schedule.pause`. If Zitadel can't be asked, or
their account is locked, that firing is skipped and the schedule stays
on.

Someone who reaches the swarm at `run` can take a schedule over with
`"run_as_me": true`; from then on it runs as them. Taking over someone
else's schedule needs `edit`.

### Teams

Teams belong to an org. An org admin makes and deletes them, and adds
or removes members. A team's maintainers can rename it and manage its
members, and anyone can leave a team. Deleting a team leaves its swarms
without an owner team and drops its grants.

When a member is removed from the org, they are also taken off every
team, their grants go, and any swarm they sponsored loses its sponsor.

In the web interface, teams are on the **Teams** page and a swarm's
access is on its own page (chapter 11).

### The API

| Endpoint | Who |
| --- | --- |
| `GET /v1/teams`, `GET /v1/teams/{id}` | any member |
| `POST /v1/teams`, `DELETE /v1/teams/{id}` | admin |
| `PATCH /v1/teams/{id}`, `POST/PATCH/DELETE /v1/teams/{id}/members[/{user}]` | admin or the team's maintainer (anyone may remove themselves) |
| `GET /v1/swarms/{id}/access` | `view`; the grants show to `own` only |
| `PATCH /v1/swarms/{id}/access`, `POST /v1/swarms/{id}/access/grants`, `DELETE /v1/swarms/{id}/access/grants/{grant}` | `own`; no one grants more than they hold |
| `GET /v1/swarms/{id}/access/effective` | `own`: each named person's level and why, and what everyone else gets by role |
| `POST /v1/swarms/{id}/access/join` | admin, restricted swarms only |
| `GET /v1/access/me` | the caller's level on each swarm they reach |
| `GET /v1/access/users/{user}`, `GET /v1/access/swarms` | admin |

Managing teams and access takes a person signed in; a personal API key
can't. Adding a person checks with Zitadel that they belong to the org
when the API has a Zitadel service account.


## System administrators

In the web interface: admin mode, **System administrators** (chapter
12). Or through the system admin API:

```bash
API=https://api.example.com
curl -H "Authorization: Bearer $TOKEN" $API/v1/admin/system-admins
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
     -d '{"email": "new.admin@example.com"}' $API/v1/admin/system-admins
curl -X DELETE -H "Authorization: Bearer $TOKEN" $API/v1/admin/system-admins/<user id>
```

A grant through the API also lets the person into Grafana and the
Temporal UI at once. Someone granted the role in Zitadel's console
instead gets the system tools within five minutes
(`SWARMFORGE_SYSTEM_ADMIN_SYNC_SECONDS`, default 300), or at once after
`POST /v1/admin/system-admins/sync`. Only users of the platform org can
be system administrators. See
[the admin API guide](../deployment/admin-api.md#new-system-administrators).

## Sign-in methods

In the web interface: admin mode, **Sign-in and identity** (chapter
12), with the steps for Google and Microsoft beside the form. Through
the API, `GET /v1/admin/identity` shows the current settings, and
`PATCH /v1/admin/identity/login` changes any of them:

| Field | Meaning |
| --- | --- |
| `password_login` | sign in with a username and password |
| `self_registration` | anyone may create their own account |
| `external_login` | sign in with an identity provider (below) |
| `mfa_required` | every user must set up a second factor |
| `hide_password_reset` | hide the "forgot password" link |
| `passkeys` | allow passkeys |

For example, to require a second factor for everyone:

```bash
curl -X PATCH -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
     -d '{"mfa_required": true}' $API/v1/admin/identity/login
```

Turning off password login is refused while nobody could sign in
another way.

**Google or Microsoft sign-in**: `POST /v1/admin/identity/providers`
with `kind` (`google` or `microsoft`), the `client_id` and
`client_secret` of the app you registered with Google or Microsoft,
for Microsoft the `tenant` (default `organizations`), and
`auto_create_users` (default `false`: the person must already be
invited, then links their account). Remove one with
`DELETE /v1/admin/identity/providers/{id}`. Registering the app at
Google or Microsoft is your step. CI doesn't cover sign-in through the
real Google or Microsoft services.

**An organization's own sign-in**: an org admin can connect the
organization's own directory (LDAP, such as Active Directory) or its own
OpenID Connect or SAML 2.0 provider (Keycloak, Entra ID, ADFS, Okta,
Google Workspace) with `/v1/org/identity`. A SAML provider is added from
its metadata (address or document), and the answer gives this
deployment's entity id and ACS address to register at the provider. It shows only on that org's login page. Each provider
can be tried before anyone relies on it (an LDAP sign-in as a person from
the directory, or a check that a sign-in through the OIDC or SAML
provider starts), and the org can then turn off passwords, which is refused
while it would lock the admin out. People who come in through the org's
provider start with no role until an org admin gives them one (Members →
Waiting for a role). In the web interface it's all on Organization →
Sign-in, with the link that signs in as the organization. A provider on
the internet works as is; one inside the network is reached only at
addresses the system admin lists at install
(`org_sign_in.internal_networks`), so no org admin can point the sign-in
service at the system's own services. See
[an organization's own sign-in](../deployment/org-sign-in.md).

**Test stand-ins for an org's own sign-in**: to try sign-in through
an organization's own Active Directory (LDAP) or an OIDC or SAML
provider without a real one, the installer can run a Samba AD domain controller
and a Keycloak server as services of the stack itself (answers
`test_idp.enabled`, off by default, compose only, nothing on the host).
Test only, not for production: see [the test identity providers
guide](../deployment/test-idp.md).

**Sign-up**: when the system admin turns it on (answers `signup`, off
by default), people create their own account from the sign-in page:
alone, working in their personal space, or with a new organization they
are the first admin of. They accept the terms and the privacy notice,
and Zitadel emails them a link to choose a password. Bots are kept out
by a small puzzle the page solves, limits per address, email and domain,
a block on throwaway mail, the removal of sign-ups nobody finished within
a day, and a Grafana alert; an outside check (Turnstile or reCAPTCHA) is
optional. See [the sign-up guide](../deployment/signup.md).

Settings the API doesn't cover (for example the text of invitation
emails) stay in Zitadel's console at `https://auth.<domain>/ui/console`.

## One sign-in for Grafana and the Temporal UI

System administrators open Grafana and the Temporal UI with their
SwarmForge account; everyone else is turned away, an org admin
included. This is on by default and set up by the installer. Grafana's
own `admin` user stays as a way in when sign-in is down:
`https://grafana.<domain>/login?disableAutoLogin=true` with
`grafana_admin_password` from `secrets.json`. Details, Helm settings
and limits: [the single sign-on guide](../deployment/sso.md).

Grafana and the Temporal UI keep a session for up to 8 hours, so
taking the role away takes effect at that person's next sign-in.

## Invitation emails

Org admins invite members with `POST /v1/members/invitations`
(chapter 10). Without a mail server, the call returns an
`invite_link` for the admin to pass on. With one, Zitadel emails the
invitation. Set it up:

- at install time, the installer's last question (Gmail or any SMTP
  server);
- later, in the web interface: admin mode, **System mail** (chapter 12),
  which checks the connection and sends a test email before saving;
- or with `PUT /v1/admin/mail` (then `POST /v1/admin/mail/test`,
  and `POST /v1/admin/mail/disable` to turn it off);
- with Helm, `email.configure: true`.

[The email guide](../deployment/email.md) covers Gmail app passwords,
Gmail's sending limits and the Helm settings.

## Getting a token to call the API

For scripts and tools on an installed system, the simplest way is a
personal API key from the web interface's **My account** page (see
[Personal API keys](#personal-api-keys) below). A short-lived Zitadel
token works too:

- **Development stack**: `./scripts/get_admin_token.sh` (chapter 4).
- **An installed system**: the installer doesn't register a login app,
  so there's no ready sign-in page that hands out a token yet. Register
  a client of your own with `deploy/ensure_login_app.py` and sign in
  through it, as [the sample login app](../integration/sample-login-app.md)
  shows. *This path hasn't been tried on an installer-made system.*

Whatever the client, it must ask for each role by name in its scope
(`urn:zitadel:iam:org:project:role:admin` and so on) and for
`urn:zitadel:iam:user:resourceowner`; without them the token carries
no roles and every call answers 403.

## Personal API keys

A script or tool that calls the API for a long time doesn't need a
sign-in: a person makes a **personal API key** on their **My account**
page (or with `POST /v1/api-keys`) and sends it as
`Authorization: Bearer sfk_...`.

- **Who it acts as**: the person who made it, in the one space it was
  made in (an organization, or their personal space). The
  `X-SwarmForge-Org` header can't move it to another space.
- **Its role**: chosen when it's made, at most the person's own role
  there (viewer, editor or admin; any of them in a personal space). It
  is fixed from then on: a key never gains a role.
- **Expiry**: 90 days by default, at most 365. Expired and revoked keys
  get the same `401 invalid API key` as a wrong one.
- **What a key can't do**, whatever its role: make, revoke or list
  other people's keys; change members, roles or the org's admin
  (`/v1/members` changes); anything under **My account** (password,
  two-step sign-in, signed-in places); and anything for system admins
  (a key is never a system admin). These answer 403.
- **Limits**: 20 active keys per person. The key is shown once; the
  server keeps only its SHA-256 and an 8-character prefix that names it
  in lists and the audit log. "Last used" is updated at most once a
  minute.
- **Revoking**: the owner revokes their own keys; an org admin sees and
  revokes every key in the org (on the **Members** page, or
  `GET /v1/api-keys?all=true`). Lowering a member's role through
  SwarmForge (the Members page or `/v1/members`, including handing the
  admin role over) revokes their keys in that org above the new role,
  and removing a member revokes all of theirs.
- **Changes made in Zitadel itself**: before a key acts, the API asks
  Zitadel about its owner. If the owner was deactivated or deleted, no
  longer has a role in the key's organization, or now has a lower role
  than the key, the key is revoked for good and the request gets 401.
  A locked owner (too many wrong passwords) is refused, but the key is
  kept, since a lock is temporary. Zitadel's answer is reused for 60
  seconds (`SWARMFORGE_API_KEY_OWNER_CHECK_SECONDS`), so a change
  stops a key within about a minute. When Zitadel can't be reached, an
  answer from the last 10 minutes is used; with none, the request gets
  `503` and can be tried again.
- **Keys nobody uses**: every hour (`SWARMFORGE_API_KEY_SWEEP_MINUTES`,
  0 turns it off) the API checks keys unused for 72 hours
  (`SWARMFORGE_API_KEY_IDLE_HOURS`) the same way. Being idle alone
  never revokes a key; only a change in Zitadel does.
- These checks need the member management service account
  (`SWARMFORGE_ZITADEL_API_TOKEN_PATH`, which `./install.sh` and the
  Helm chart set up). Without it a key keeps its role until it is
  revoked or expires, and the API logs a warning at start (appendix B).

Every request made with a key is recorded in the audit log under its
owner, with the key's id (`via_key`); making and revoking keys are
`api_key.create` and `api_key.revoke`. A key revoked because of a
change in Zitadel is recorded with actor `system` / `zitadel-check` and
the reason.

