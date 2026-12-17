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
| `viewer` | read the org's swarms, runs, connectors (without secrets), saved model keys (without keys) and tool policy |
| `editor` | also create and edit swarms, start runs, add connectors |
| `admin` | also manage members, save and delete model keys, delete connectors, set the tool policy, read and verify the audit log |
| `system_admin` | run the deployment: `/v1/admin/*`, `/v1/deployment/*`, `/admin/deployment`, Grafana, the Temporal UI |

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

## System administrators

Grant or take back `system_admin` through the system admin API:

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

`GET /v1/admin/identity` shows the current settings, and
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
- later, with `PUT /v1/admin/mail` (then `POST /v1/admin/mail/test`,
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

