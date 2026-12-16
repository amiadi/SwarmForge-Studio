# 4. The development stack

**Status: Ready**, for development and evaluation only.

`docker-compose.yml` at the root of the repository runs the platform on
one machine: Postgres, Temporal with its UI, Zitadel and its login UI,
the API and a worker. It has plain-text default passwords, no TLS and
no monitoring. **Never expose it to the internet.** For anything real,
use `./install.sh` (chapter 3).

## Starting it

The recommended way, which also runs the database migrations and
generates an encryption key for stored secrets:

```bash
./scripts/dev_stack_up.sh                         # localhost only
./scripts/dev_stack_up.sh 192.168.1.50            # also reachable on this LAN address
./scripts/dev_stack_up.sh 192.168.1.50 my.domain  # and on this name
```

| Service | Address |
| --- | --- |
| API | http://localhost:8000 (`/healthz`, `/readyz`, `/docs`) |
| Temporal UI | http://localhost:8080 (no sign-in) |
| Zitadel console | http://localhost:8081 |
| Zitadel login UI | http://localhost:3001 |
| Postgres | localhost:5432 |
| Temporal (gRPC) | localhost:7233 |

Every address you give also works in place of `localhost`. Zitadel
answers only to host names it has been told about, and learns each by a
restart; the script does that restart once per address, and running it
again with a new address adds that one without losing the others.

Plain `docker compose up -d --build` also works, but only from
`localhost` on the same machine, and you run the migrations yourself:

```bash
docker compose up -d --build
docker compose run --rm api alembic upgrade head
```

## Files it keeps

`dev_stack_up.sh` keeps local state in `.swarmforge-dev/`, which git
ignores:

| Path | What |
| --- | --- |
| `secrets_keys` | the encryption key ring for stored model keys, connector secrets and Temporal payloads. Back it up if the stack holds anything you need |
| `zitadel-members/members.pat` | the member-management token, when made (below) |
| `admin-api/zitadel-admin.pat` | the system admin API's Zitadel token, when made (below) |
| `smtp/` | the mail password and settings from `smtp_setup.sh` |

Settings you pass as environment variables last only for the shell
that set them. Put the ones you rely on in a `.env` file next to
`docker-compose.yml` (git ignores it); Compose reads it on every start.

## First organization and admin

Follow [Auth and multi-tenancy](../technical-reference.md#auth--multi-tenancy-appapiauthpy)
in the technical reference: sign in to the console with Zitadel's
default admin, make an instance admin service account and token once,
then let the seed script create the organization, project, roles and
admin:

```bash
ZITADEL_SEED_PAT=<instance admin token> python -m deploy.seed_admin_org \
    --user-email you@example.com --username you
```

Always pass `--user-email` and `--username`; the script's defaults are
the maintainer's own account.

## Getting a token for the API

```bash
./scripts/get_admin_token.sh               # against localhost
./scripts/get_admin_token.sh 192.168.1.50  # against a LAN address
```

opens a device sign-in: approve it in the browser, and the script
prints an access token with your roles, to use as
`Authorization: Bearer <token>`. `/admin/deployment` also has a
**Log in** button, once a login app is registered with
`deploy/ensure_login_app.py` (see
[the sample login app](../integration/sample-login-app.md)).

## Optional parts

- **Member management** (`/v1/members`): make its token once, as
  `dev_stack_up.sh` reminds you; see
  [the members guide](../deployment/members.md#development-stack).
- **System admin API** (`/v1/admin/*`, Zitadel settings only; the dev
  stack has no Grafana): see
  [the admin API guide](../deployment/admin-api.md#dev-stack).
- **Invitation emails**: `./scripts/smtp_setup.sh`; see
  [the email guide](../deployment/email.md#development-stack).
- **Adding an address with no restart**: `./scripts/zitadel_system_key.sh`
  once, then `POST /v1/deployment/domains` or the button on
  `/admin/deployment` (system administrators). Without it, re-run
  `dev_stack_up.sh` with the new address.
- **A model on the same machine**: save it as a local model key
  (chapter 7) with the address `http://host.docker.internal:<port>/v1`.

## Known quirks

- A browser on another machine that gets "Instance not found" from
  Zitadel is using an address the stack wasn't started with. Re-run
  `dev_stack_up.sh` with it.
- `/admin/deployment` answering 401 after a plain `docker compose up -d`
  from a new shell means the API lost the list of trusted addresses.
  Use `dev_stack_up.sh`, or keep the settings in `.env`.
- A Zitadel instance first started before Login v2 redirects were
  fixed may still redirect to one old host. Clear it once with
  `curl -X DELETE http://<host>:8081/v2/features/instance -H "Authorization: Bearer <instance admin token>"`.
