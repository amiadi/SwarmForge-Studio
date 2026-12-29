# 14. Troubleshooting

**Status: Ready.** Each entry is based on what the code returns or
logs today.

## Where to look first

| Source | What it has |
| --- | --- |
| `<work dir>/install.log` | every command the installer ran, with secrets redacted |
| `./install.sh status` | what's running and one health check |
| `GET /readyz` | which dependency is down: `postgres` or `temporal` |
| Grafana, Explore, Loki | the API's and worker's logs as JSON lines, with the request id and trace id |
| The `X-Request-ID` response header | the id to search the logs for, for any API call |
| `docker logs`, `kubectl logs` | a container that won't start |

## The installer

| Symptom | Cause and fix |
| --- | --- |
| Exits with 2 | The answers are missing or invalid; the message names the key. In `--non-interactive` mode every needed answer must be in the file |
| Exits with 3 | A pre-flight check failed (memory, disk, a port in use, a missing tool, an address range clash). Nothing was changed. Fix what it names and run it again |
| Exits with 4 | Deploying or the health check failed. It printed the container states and last log lines, saved them to `install.log`, and rolled back |
| Port 80 or 443 is taken | The installer says by what and offers other ports. It never stops what's using them; choose others (`ports.http`, `ports.https`) |
| The seed didn't run on a re-install | Zitadel's one-time token exists only on its very first start and lasts a day. Run `deploy/seed_admin_org.py` by hand with `ZITADEL_SEED_PAT` |
| Exits with 5 | The system runs, but a step you asked for didn't get done: email, the web interface's or the tools' sign-in, the admin API, sign-up. The output ends with a "Not finished" list, and each step's warning above it says why. Fix the cause and run it again |
| A step says it needs an instance admin token | Zitadel's one-time token lasts a day; after that the installer uses the system admin API's own account (`zitadel_admin_api_token` in `secrets.json`). An install that doesn't have that account yet needs `ZITADEL_SEED_PAT=<token> ./install.sh` once (chapter 13) |

## Reaching the system

| Symptom | Cause and fix |
| --- | --- |
| The browser warns about the certificate | With the system's own CA, the machine doesn't trust `ca.crt` yet (chapter 3) |
| The hostnames don't resolve | With your domain, the DNS records are missing; with the system's DNS, the conditional forwarder (or `/etc/hosts`) is missing |
| After installing on k3s, the host can't resolve any name | An install from before this fix put the system's DNS on a LoadBalancer Service, and k3s's ServiceLB took the host's port 53. Re-run `./install.sh` (it switches the Service to ClusterIP), or right away: `kubectl -n swarmforge patch svc swarmforge-dns -p '{"spec":{"type":"ClusterIP"}}'` |
| Let's Encrypt fails | The hostnames must resolve publicly to the host, and ports 80 and 443 must be reachable from the internet |
| "Instance not found" from Zitadel (development stack) | The stack wasn't started with that address; re-run `dev_stack_up.sh` with it (chapter 4) |

## API answers

| Answer | Cause and fix |
| --- | --- |
| 401 | No token, an expired token, or a token from an address the API doesn't trust. Sign in again |
| 403 `requires at least 'editor' role, has frozenset()` | The token carries no roles: the client didn't ask for each role by name in its scope (chapter 6) |
| 403 on `/v1/admin/*` or `/admin/deployment` | The caller isn't a system administrator, or holds `system_admin` in an org other than the platform org |
| 403 when saving a swarm or starting a run | The org's tool policy refuses one of its tools (chapter 8) |
| 404 for an item that exists | It belongs to another org. That's by design |
| 409 on members | The last admin can't be demoted or removed; the email belongs to another org's user; or the caller has no org |
| 412 when editing a swarm | Someone changed it since you read it. Read it again and re-apply the edit |
| 429 | Rate limit. Wait the `Retry-After` seconds; the limits are in chapter 8 |
| 422 when connecting an OIDC provider | The issuer, client id or secret has a known mix-up, named in the answer (for Entra ID: a domain or `common` instead of the tenant id, the tenant id as the client id, the Secret ID instead of the Value). See [an organization's own sign-in](../deployment/org-sign-in.md#microsoft-entra-id) |
| An organization's test sign-in fails | The page shows the provider's message and what it most likely means; Entra ID's `AADSTS` codes are listed in [the guide](../deployment/org-sign-in.md#microsoft-entra-id) |
| 501 on `/v1/members` | The member-management token is missing. Re-run the installer (with `ZITADEL_SEED_PAT` on an older install); see [members](../deployment/members.md) |
| 501 on part of `/v1/admin/*` | That part's service token (Zitadel or Grafana) is missing. Same fix; see [the admin API guide](../deployment/admin-api.md#the-service-accounts) |
| 502 on `/v1/admin/*` | Zitadel, Grafana or Temporal refused or couldn't be reached; the message is that tool's own |
| 503 from `/readyz` | Postgres or Temporal is down; the body names which |

## Runs

| Symptom | Cause and fix |
| --- | --- |
| A run fails at once, without retrying | A tool the policy refuses, a service the user hasn't connected (or whose connection expired), or a saved model key that was deleted. The run's error says which |
| A run stops with "isn't known whether it finished" | The worker stopped in the middle of a write to another service (a mail, a message). The run stops instead of sending it a second time. Check in that service whether it went out, then run again if it didn't |
| A run fails with "the turn took longer than the … minutes this swarm allows" | One agent needed more time than the swarm gives a turn, usually on a slow local model. Raise **Longest agent turn** on the swarm's page, use a smaller model, or split the work between agents. It isn't retried by itself |
| A run stood still for about a minute, then went on | The worker running it stopped, and another one took the turn over once its heartbeats had been missing for 60 seconds |
| A run needs a key but none was sent | The org has no saved model key. Save one (chapter 7), or send one with the run |
| A local model check fails | The worker can't reach the model server's address. Test from inside the stack with `POST /v1/model-credentials/{id}/check` |
| The model field shows no list, or an empty one | The space has no saved local server key, or the API can't reach the server's address right now. **Model keys** > **Check** shows which; a model can still be typed in as `provider/model` |
| A run fails with "LLM Provider NOT provided" | The agent's model has no provider in front of it (`llama3.2` instead of `ollama/llama3.2` or `openai/llama3.2`). Pick the model from the list, or type it with its provider |
| A schedule never fires | It's paused, a **Once** time already passed, or Temporal or the worker is down (a firing more than 15 minutes late is skipped). The swarm's page shows the next run, or that Temporal can't be reached |
| A schedule fires but starts no run | The reason is under the schedule and in the audit log (`schedule.fire`): usually no saved model key, a tool the policy now blocks, or the last run still going |
| A schedule is marked as missing in Temporal | Temporal's data was reset or restored apart from the database. Press **Recreate** (chapter 13) |
| Plugin tools refuse to run | The kernel sandbox can't be enforced in `strict` mode. Run `python -m app.security.sandbox_check` in the worker (chapter 8) |

## Email and alerts

| Symptom | Cause and fix |
| --- | --- |
| Invitations come back as links, not emails | No mail server is set up. `GET /v1/admin/mail`; set one up (chapter 6) |
| Gmail stopped sending | The app password was revoked (the Google password changed) or the daily limit was reached. See [the email guide](../deployment/email.md) |
| Zitadel refuses the sender address | Its domain policy requires a sender on the instance's own domains |
| The mail test answers 501 | Some Zitadel versions can't send a test email. Invite someone to check |
| Nobody receives alerts | No recipient is set. `GET /v1/admin/monitoring` shows the recipients and the last delivery's error (chapter 9) |
| Grafana's sign-in through SwarmForge is down | Use the local admin: `https://grafana.<domain>/login?disableAutoLogin=true` (chapter 6) |
| `AUDIT WRITE FAILED` in the logs | An audit event couldn't be written; the request itself went through. Check the database |
