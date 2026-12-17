# 13. Routine maintenance

**Status: Partial.** Re-running the installer on an unchanged install
is tested in CI. Upgrading an install made with an older version,
restoring from a backup, and rotating encryption keys on an installed
system have not been run end to end; each is marked below.

## A regular schedule

| How often | What | Where |
| --- | --- | --- |
| Daily | Look at `GET /v1/admin/overview` or Grafana's **Service health** dashboard; act on firing alerts | chapters 9, 10 |
| Daily | Store the audit chain's head (`GET /v1/audit/verify` per org) somewhere write-once | chapter 8 |
| Daily or weekly | Back up the databases | below |
| After every change to the install | Back up the work directory | below |
| Monthly | `secrets_cli status` exits 0; `./install.sh status` is healthy | chapter 8 |
| At least once a year | Re-run `./install.sh` (or a Helm upgrade) so service tokens and the system CA's server certificate are renewed | below |
| Yearly, or at once after a leak | Rotate the encryption keys | chapter 8 |

## Checking health

```bash
./install.sh status
```

shows what's running and runs one health check over HTTPS: the API's
`/healthz` and `/readyz` (Postgres and Temporal), Zitadel and its login
page, and Grafana. It also says how long the member-management token
is valid.

## Changing settings

Re-run the installer from the same checkout. It loads the saved
answers from the work directory, so Enter keeps every answer and you
change only what you need:

```bash
./install.sh                      # guided, with the saved answers offered
./install.sh --non-interactive    # the saved answers, no questions
```

A re-run reuses the saved secrets, leaves an up-to-date database schema
alone, and restarts only what changed. If the new configuration fails
its health check, it rolls back to the last healthy one.

## Upgrading

1. Back up the databases and the work directory (below).
2. Update the checkout: `git pull` (or check out a release tag).
3. Re-run `./install.sh`. With `images.source: build` it rebuilds the
   images; the `migrate` job brings the SwarmForge database up to date,
   and the Temporal schema job does the same for Temporal.
4. Run the checks in chapter 15.

Some features need a one-time Zitadel instance admin token on an
install made before they existed (member management, the system admin
API, one sign-in for the system tools). Give it for that one run:

```bash
ZITADEL_SEED_PAT=<instance admin token> ./install.sh
```

[The members guide](../deployment/members.md#upgrading-an-install-made-before-member-management)
shows how to make such a token in Zitadel's console. Type it into the
command; don't keep it in a file in git or send it in a chat.

*Upgrading a real install made with an older version hasn't been
tested yet.*

## Things that expire

| What | Lifetime | Renewed by |
| --- | --- | --- |
| Member-management token (`swarmforge-members`) | 1 year | every installer run or Helm upgrade, once it's within 30 days of expiry (`SWARMFORGE_MEMBERS_RENEW_DAYS`) |
| System admin API's Zitadel token (`swarmforge-admin-api`) | 1 year | every installer run or Helm upgrade, the same way |
| Server certificate from the system's own CA | 397 days | re-running the installer within 30 days of expiry |
| The system's own CA | 10 years | not automated |
| Let's Encrypt certificate | about 90 days | automatically (Caddy, or cert-manager on Kubernetes); *untested on a real server* |
| Gmail app password for invitation emails | until the Google account's password changes | make a new one and re-run the installer, or `PUT /v1/admin/mail` |
| Zitadel's one-time admin token from the first start | 1 day | not renewable; later runs use `ZITADEL_SEED_PAT` when they need one |

Nothing renews these on a schedule of its own. Run the installer (or a
Helm upgrade) at least once a year.

**A leaked or lost member-management token:**
`./install.sh --rotate-members-token` makes a new one and deletes all
others. See [the members guide](../deployment/members.md#when-the-token-is-lost-or-leaked).

## Backups

The platform doesn't back itself up. Back up two things.

**The work directory** (`~/.swarmforge`), after every install or
change. `secrets.json` holds the encryption keys; without them, stored
model keys, connector secrets and personal connection tokens can't be
decrypted, even from a good database backup. Keep it apart from the
database backups, so one leak doesn't expose both.

**The databases**: `swarmforge` (swarms, runs and their events, saved
model keys, connectors, personal connections, tool policies, swarm
schedules, audit log), `zitadel` (users, organizations, sign-in
settings), `temporal` and `temporal_visibility` (running workflows).
With the system's own Postgres, for example:

```bash
# compose (check the container name with docker ps)
docker exec swarmforge-postgres-1 pg_dumpall -U postgres > swarmforge-$(date +%F).sql
# k3s or Kubernetes
kubectl -n swarmforge exec postgres-0 -- pg_dumpall -U postgres > swarmforge-$(date +%F).sql
```

*These are the standard Postgres commands, not yet tried on an
installed system, and restoring has not been tested.* With your own
Postgres server, back it up as you already do. Grafana's dashboards and
alert rules are recreated by the installer; the monitoring data itself
is usually not worth backing up.

A swarm's schedules are kept in two places: the schedule itself in
`swarmforge`, and its timing in Temporal (in `temporal`). If the two
don't match after a restore, the swarm's page marks each schedule
Temporal no longer has, and **Recreate** (or `PATCH
/v1/swarms/{id}/schedules/{schedule_id}` with `{}`) puts it back. A
schedule left in Temporal whose row is gone removes itself the next
time it fires.

## Data that grows

| Data | Kept | Cleaning up |
| --- | --- | --- |
| Finished Temporal workflows | the namespace's retention | `PATCH /v1/admin/temporal` (chapter 10) |
| Metrics, logs, traces | 14 days by default | chapter 9 |
| Live run events (`run_events`) | as long as their run | no retention job yet |
| Audit log | indefinitely | a reviewed change only; see [the audit log](../security/audit-log.md#retention) |
| Runs and swarms | indefinitely | no retention job yet |

## Removing the installation

```bash
./install.sh uninstall           # removes the stack, keeps the data volumes
./install.sh uninstall --purge   # also deletes the databases and volumes
```

`--purge` can't be undone. Back up first.
