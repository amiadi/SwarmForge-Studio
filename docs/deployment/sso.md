# One sign-in for the system tools

System administrators reach every part of a SwarmForge deployment with
the same SwarmForge account: the API's deployment settings
(`/admin/deployment`, `/v1/deployment/*`), Grafana (metrics, logs,
traces and alerts, at `grafana.<domain>`) and the Temporal UI
(workflows and their history, at `temporal.<domain>`). Nobody else gets
in, an org admin included.

## Who is a system administrator

The role `system_admin` of the main project ("SwarmForge Studio API"),
granted **in the platform org** (the org the installer's seed creates).
The same role granted in any other org counts for nothing, so a
customer org's admin can't make themselves one. The API reads the
platform org from `SWARMFORGE_PLATFORM_ORG_ID` (the installer sets it;
empty falls back to `SWARMFORGE_UNLIMITED_ORG_ID`).

The seed makes its first admin a system administrator. An org admin
can't change or remove a system administrator through `/v1/members`,
and a system administrator keeps the role when their org role changes.

Front ends must ask for each role by name in the sign-in scope
(`urn:zitadel:iam:org:project:role:system_admin` and so on): the main
project doesn't put roles in tokens unless they're asked for. See
[the sample login app](../integration/sample-login-app.md).

## How the tools sign in

`deploy/ensure_system_access.py` sets this up in Zitadel, and is safe to
run again:

- the role `system_admin` on the main project;
- a second project, **SwarmForge System**, in the platform org, that
  signs in only users holding its own `system_admin` role (Zitadel's
  "check for project on authentication") and puts that role in tokens;
- in it, one application per tool: **Grafana** (redirect
  `<grafana>/login/generic_oauth`) and **Temporal UI** (redirect
  `<temporal>/oauth2/callback`);
- the SwarmForge System project's grants kept in step with who holds
  `system_admin` on the main project, so the main project stays the one
  place to decide.

Grafana signs in with its own OAuth support and makes system
administrators Grafana server admins. The Temporal UI has no login of
its own, so `oauth2-proxy` stands in front of it. Both redeem the sign-in
code and fetch Zitadel's keys through a small internal gateway (Caddy,
`sso-gateway`), so they don't need to trust or resolve the public
address from inside the stack.

Grafana's local `admin` user stays, for scripts and as a way in when
the sign-in service is down: `https://grafana.<domain>/login?disableAutoLogin=true`,
password `grafana_admin_password` in `secrets.json` (or the Secret).

## ./install.sh

On by default (`system_tools` in the answers; see
[the deployment guide](README.md)). After the seed, the installer runs
the script inside the api image and keeps the client ids in
`state.json` (`sso`) and the client secrets in `secrets.json`. The
tools are wired to the sign-in only once their applications exist, and
the stack restarts once with the new settings.

Setting up, or changing an address, needs an instance admin's token. On
a fresh install the installer uses the one Zitadel writes on its first
start (valid for one day). Later runs with nothing new only keep the
grants in step, with the member-management token. To set this up on an
install made earlier, run the installer once with an instance admin's
token, as in [the members guide](members.md#upgrading-an-install-made-before-member-management):

```bash
ZITADEL_SEED_PAT=<instance admin token> ./install.sh
```

Until that run, Grafana keeps its own login and the Temporal UI isn't
deployed.

**Giving someone the role.** Use the system admin API,
`POST /v1/admin/system-admins` ([the admin API guide](admin-api.md#new-system-administrators)):
it grants the role on both projects, so the person reaches Grafana and
the Temporal UI at once. A grant made in Zitadel's console on the main
project is copied to the SwarmForge System project within five minutes
(`SWARMFORGE_SYSTEM_ADMIN_SYNC_SECONDS`), or at once with
`POST /v1/admin/system-admins/sync`.

## Helm alone (Argo CD)

Run the script once against your Zitadel, as an instance admin, for
example from the api pod:

```bash
kubectl -n swarmforge exec -i deploy/api -- python -m deploy.ensure_system_access --stdin --json \
  --org-id <platform org id> --main-project-id <main project id> \
  --grafana-url https://grafana.example.com --temporal-url https://temporal.example.com \
  --new-secret grafana --new-secret temporal <<EOF2
<instance admin token>

EOF2
```

(stdin: the admin token on the first line, the member-management token,
or nothing, on the second; set `ZITADEL_SEED_ISSUER=http://zitadel:8080`
and `ZITADEL_SEED_HOST=<auth host[:port]>` when running it inside the
cluster.) It prints the client ids and secrets once. Put the ids in your
values and the secrets in the chart's Secret:

```yaml
api:
  platformOrgId: "<platform org id>"
hosts:
  temporal: temporal.example.com
sso:
  enabled: true
  grafanaClientId: "<grafana client id>"
  temporalClientId: "<temporal client id>"
```

Secret keys: `sso-grafana-client-secret`, `sso-temporal-client-secret`
and `sso-temporal-cookie-secret` (32 random characters, for example
`openssl rand -hex 16`).

## The web interface

The web interface for users and organizations (`<api>/app/`,
[chapter 11 of the manual](../manual/11-web-interface.md)) signs in
with its own application in the **main** project, not in SwarmForge
System, because every user signs in to it, not only system
administrators:

- **SwarmForge Web**: a public client (no secret), Authorization Code
  with PKCE, redirect `<api>/app/callback`, sign-out back to
  `<api>/app/`, roles in the tokens.

The same script creates it, with `--web-url <api address>`. The
installer always passes it, so the interface gets its sign-in even when
`system_tools.single_sign_on` is off; in that case it adds `--web-only`,
which sets up this one application and nothing else. The client id goes
to `state.json` (`sso.web`) and to the API as `SWARMFORGE_WEB_CLIENT_ID`.

On an install made before the interface, run the installer once with
an instance admin's token, as above. With Helm alone:

```bash
kubectl -n swarmforge exec -i deploy/api -- python -m deploy.ensure_system_access --stdin --json \
  --org-id <platform org id> --main-project-id <main project id> \
  --web-url https://api.example.com --web-only <<EOF2
<instance admin token>

EOF2
```

and put the client id it prints in `api.webClientId`.

## Checking it

`scripts/check_sso.sh` signs in as a throwaway system administrator and
a throwaway org admin and checks that only the first gets into Grafana,
the Temporal UI and the deployment settings. CI runs it after every
install (`.github/workflows/deploy.yml`).

## Known limits

- A `system_admin` grant made in Zitadel's console, not through the
  admin API, reaches Grafana and the Temporal UI within five minutes.
- Grafana and oauth2-proxy keep a session for up to 8 hours; removing
  the role takes effect at the next sign-in.
