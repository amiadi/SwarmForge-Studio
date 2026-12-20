# 15. Tests after a deployment

**Status: Partial.** Steps 1 to 6 are what CI runs after every install
(`.github/workflows/deploy.yml`), so the commands below are tested,
with the system's own DNS and CA, together with `scripts/check_web.sh`
(the web interface's pages and a schedule, chapter 11). Steps 7 to 10
are manual and need a real model and a real person.

Run them after a first install, after an upgrade, and after any change
to DNS, certificates or sign-in.

The examples use the system's own CA and DNS zone `swarmforge.internal`
on host address `$HOST_IP`, as CI does. With your own domain and a
public certificate, leave out `--cacert` and `--resolve`.

```bash
W=~/.swarmforge                 # the work directory
CURL="--cacert $W/certs/ca.crt --resolve api.swarmforge.internal:443:$HOST_IP \
      --resolve auth.swarmforge.internal:443:$HOST_IP \
      --resolve grafana.swarmforge.internal:443:$HOST_IP \
      --resolve temporal.swarmforge.internal:443:$HOST_IP"
```

## 1. Health

```bash
./install.sh status
curl $CURL https://api.swarmforge.internal/healthz
curl $CURL https://api.swarmforge.internal/readyz
```

Pass: `status` is healthy; `/healthz` answers 200; `/readyz` answers
200 with `postgres` and `temporal` both `ok`.

## 2. Sign-in, and the first admin

Open `https://auth.<domain>/ui/console`, sign in as the first admin
with the password the installer showed, and change it. With a token
from that admin (chapter 6), `GET /v1/me` should show the platform org,
the `admin` role and `system_admin`.

## 3. Member management

Needs an instance admin token and the login UI's own token. Use the
system admin API's own account (an instance admin; its token lasts a
year and an installer run renews it in its last 30 days), kept in
`secrets.json`. The login UI's token is in Zitadel's first start volume
and doesn't expire. On compose:

```bash
token=$(jq -r .zitadel_admin_api_token $W/secrets.json)
login=$(docker run --rm -v swarmforge_zitadel-bootstrap:/b:ro --entrypoint cat postgres:15.20 /b/login-client.pat)
ZITADEL_ADMIN_TOKEN=$token LOGIN_CLIENT_TOKEN=$login \
  ORG_ID=$(jq -r .seed.org_id $W/state.json) PROJECT_ID=$(jq -r .seed.project_id $W/state.json) \
  scripts/check_members.sh https://auth.swarmforge.internal https://api.swarmforge.internal $CURL
```

Pass: a throwaway org admin lists the members, invites someone and
removes them again. The script deletes what it made. Don't use Zitadel's
first-start token (`admin.pat` in the same volume) for these checks: it
expires a day after the first start, and the checks then fail with 401.
The same `token` and `login` serve steps 4, the web check and the
organization sign-in check.

## 4. One sign-in for the system tools

```bash
ZITADEL_ADMIN_TOKEN=$token LOGIN_CLIENT_TOKEN=$login \
  ORG_ID=$(jq -r .seed.org_id $W/state.json) PROJECT_ID=$(jq -r .seed.project_id $W/state.json) \
  SYSTEM_PROJECT_ID=$(jq -r .sso.system_project_id $W/state.json) \
  scripts/check_sso.sh https://auth.swarmforge.internal https://api.swarmforge.internal \
    https://grafana.swarmforge.internal https://temporal.swarmforge.internal $CURL
```

Pass: a throwaway system administrator gets into Grafana (as a server
admin), the Temporal UI and the deployment settings, and a throwaway
org admin is turned away by all three. It also checks `/v1/admin`.

## 5. Monitoring

Send a few real API requests first (health checks aren't recorded):

```bash
for i in 1 2 3 4 5; do curl -s -o /dev/null $CURL https://api.swarmforge.internal/v1/me; done
GRAFANA_PASSWORD=$(jq -r .grafana_admin_password $W/secrets.json) \
  scripts/check_observability.sh https://grafana.swarmforge.internal $CURL
```

Pass: Grafana answers, its three data sources work, the dashboards and
alert rules are loaded, and metrics, logs and traces have arrived. With
`CHECK_RUNS=1` it also waits for a swarm run's metrics; start a run
first (step 8).

## 6. Alert delivery (test installs only)

`check_alerts.sh` replaces the install's alert routing, so run it on a
test install, or set your recipients again afterwards:

```bash
python scripts/alert_sink.py 8080   # on a machine Grafana can reach
GRAFANA_PASSWORD=$(jq -r .grafana_admin_password $W/secrets.json) \
  scripts/check_alerts.sh https://grafana.swarmforge.internal http://<sink host>:8080/ \
  "Worker: no metrics arriving" $CURL
```

then stop the worker. Pass: the rule fires and the sink prints the
alert. Start the worker again. On a production install, check the real
recipient instead: `GET /v1/admin/monitoring` shows the last delivery
and its error.

## 7. Security checks

Inside the stack (the command prefixes are in chapter 8):

```bash
<worker prefix> python -m app.security.sandbox_check     # exit 0: strict sandbox works here
<api prefix> python -m app.security.secrets_cli status   # exit 0: every stored value decrypts
```

and, as an org admin, `GET /v1/audit/verify` returns `"ok": true`.
*The sandbox check inside Docker's and Kubernetes' default security
profiles hasn't been run in CI.*

## 8. A real swarm run

As an org admin, with a model you can reach:

1. Save a model key (`POST /v1/model-credentials`, chapter 7). For a
   self-hosted server, `POST /v1/model-credentials/{id}/check` lists
   its models.
2. Create a small swarm (`POST /v1/swarms`) with one or two agents.
3. Start a run (`POST /v1/swarms/{id}/runs` with `{"task": "..."}`) and
   follow it with `GET /v1/runs/{id}/events`.
4. In the Temporal UI, the workflow shows with `binary/encrypted`
   payloads; in Grafana, **Runs, agents and models** shows the run.

Pass: the run ends `succeeded`, its events show each agent's steps, and
no key or prompt appears in Temporal or the logs.

## 9. Invitation email

If a mail server is set up: `POST /v1/admin/mail/test` (some Zitadel
versions answer 501 to this), then invite a real address with
`POST /v1/members/invitations` and open the emailed link. Pass: the
link opens Zitadel's invite page on the public sign-in address.

## 10. A scheduled run

After test 8, on the same swarm's page (or with
`POST /v1/swarms/{id}/schedules`):

1. Add a schedule with **Cron expression**, `* * * * *` (every minute),
   and the model key from test 8.
2. Within two minutes, the schedule shows a last run, and that run is
   marked **Scheduled** in **Runs**.
3. **Pause** it: the next run disappears. Then delete it.

Pass: the run starts by itself and succeeds, `schedule.fire` shows in
the audit log, and nothing fires after the schedule is paused.
`scripts/check_web.sh` runs the same steps, without a model key.

## Recording the result

Keep the date, the version (commit) and each step's result with the
install's records. Anything that fails goes to chapter 14 first.
