# 3. Installing with ./install.sh

**Status: Partial.** The three install paths CI runs (Docker Compose,
Docker Swarm and k3s in Docker, each with the system's own DNS and CA)
are tested on every change to the installer. Let's Encrypt, your own
certificate, an external Postgres, k3s installed from scratch on a real
host, and upgrades of old installs are not; see
[Appendix B](b-known-limits.md).

The full reference is [the deployment guide](../deployment/README.md).
This chapter is the order of work.

## 1. Get the code

```bash
git clone https://github.com/amiadi/SwarmForge-Studio.git
cd SwarmForge-Studio
```

Keep this checkout: re-running `./install.sh` from it is how you change
settings and upgrade (chapter 13).

## 2. Run the installer

Guided, answering each question (Enter takes the recommended answer):

```bash
./install.sh
```

Unattended, from an answers file (start from
[`answers.example.json`](../deployment/answers.example.json)):

```bash
./install.sh --answers my-answers.json --non-interactive
```

Useful options: `--dry-run` shows the commands without running them,
`--yes` skips the final go-ahead, `--target` overrides the answers
file's target, `--workdir` (or `SWARMFORGE_WORKDIR`) moves the work
directory from `~/.swarmforge`.

## 3. What it does

In order: looks at the host, asks what it can't work out, runs the
pre-flight checks, shows the plan and waits for your go-ahead, deploys,
checks health over HTTPS through the real entry point, creates the
first organization and admin, sets up the service accounts for member
management and the system admin API, wires Grafana and the Temporal UI
to the one sign-in, sets up invitation emails if you asked for them,
and prints what's left for you. If a step after the start fails, it
shows why and rolls back to the last configuration that was healthy.
[The deployment guide](../deployment/README.md#what-it-does-in-order)
lists every step.

The installer exits with:

| Code | Meaning |
| --- | --- |
| 0 | done |
| 1 | an unexpected error |
| 2 | the answers are missing or invalid |
| 3 | a pre-flight check failed (nothing was changed) |
| 4 | the deployment or its health check failed (rolled back) |
| 5 | the system runs, but a step you asked for (email, sign-in, the admin API, sign-up) failed; the end of the output lists them |

Everything it ran is in `install.log` in the work directory, with
secrets redacted.

## 4. Write down what the summary shows

At the end it prints:

- the API address (with `/healthz`, `/readyz` and the interactive API
  docs at `/docs`);
- the sign-in console (`https://auth.<domain>/ui/console`);
- Grafana and the Temporal UI, and whether they use the one sign-in;
- whether member management has a valid token, and until when;
- **the first admin's password, shown once.** Sign in with it and
  change it.

## 5. Finish what only you can do

- **Trust the CA** (with the system's own CA): install
  `<work dir>/certs/ca.crt` once on every machine and browser that uses
  SwarmForge. The installer prints the command for Debian and Ubuntu.
- **DNS**: with your own domain, create the records it printed. With
  the system's own DNS zone, add a conditional forwarder for that zone
  on your network's DNS (it prints the line for dnsmasq and Windows
  Server), or add the hostnames to `/etc/hosts` on a single machine. On
  k3s and Kubernetes the DNS server is on the cluster's own address (it
  prints that cluster IP), so the host's own DNS keeps working. For
  computers on your network it answers only if you asked for that, at
  the node's address on port 5354 by default (never 53, which would take
  over the host's own lookups). On the node itself, use `/etc/hosts`.
- **Back up the work directory**, above all `secrets.json`: it holds
  the keys that decrypt stored model keys and connector secrets.
- **Set where alerts go**: until then, firing alerts show only in
  Grafana (chapter 9).
- **Run the post-deployment checks** in chapter 15.

## Other installer commands

```bash
./install.sh status                 # what's running, and one health check
./install.sh render                 # write the deployment files only
./install.sh uninstall              # remove the stack, keep the data
./install.sh uninstall --purge      # also delete the databases and volumes
./install.sh --rotate-members-token # new member-management token (chapter 13)
```

## Helm and Argo CD without the installer

The k3s and Kubernetes targets use the Helm chart in
`deploy/helm/swarmforge`. To manage it with Argo CD,
`./install.sh render` writes `values.json` (no secrets in it) and
`secret.json` for the one Kubernetes Secret the chart reads. Keep the
chart and values in Git, and create the Secret with your secrets tool.

Steps the installer does for you need to be set up in the chart
instead, each described in its own guide:

| Step | Helm values | Guide |
| --- | --- | --- |
| Member management token | `members.configure: true` | [members](../deployment/members.md#helm-without-the-installer) |
| System admin API tokens | `adminApi.configure: true`, `adminApi.systemProjectId` | [admin API](../deployment/admin-api.md#helm-without-the-installer) |
| One sign-in for Grafana and the Temporal UI | `sso.*`, after running `deploy/ensure_system_access.py` once | [single sign-on](../deployment/sso.md#helm-alone-argo-cd) |
| Invitation emails | `email.configure: true` | [email](../deployment/email.md#helm-without-the-installer) |
| Monitoring | `observability.*` | [monitoring](../observability/README.md) |

The first organization and admin (`deploy/seed_admin_org.py`) are not a
chart job: run the script once against the new Zitadel, as its
docstring describes.

## Images

By default the installer builds the api and worker images from the
checkout (`images.source: build`). To use published images, set
`images.source: registry` with `images.api` and `images.worker`.
Images are published to GitHub Container Registry (GHCR) only when the
`images.yml` workflow is started by hand or a `v*` tag is pushed;
publishing on a real version tag hasn't been tried yet.
