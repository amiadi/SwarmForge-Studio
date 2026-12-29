# Deploying SwarmForge Studio

`./install.sh` deploys the whole platform (API, worker, Postgres, Temporal,
Zitadel and its login UI, an HTTPS entry point, and monitoring with
Prometheus, Loki, Tempo and Grafana) onto what the host
already has: plain Docker, Docker Swarm, k3s, or any Kubernetes cluster
`kubectl` can reach. It asks only what it can't work out itself, checks the
host before it changes anything, checks the result over HTTPS the way a
client connects, and sets up the first SwarmForge organization and admin.

```bash
git clone https://github.com/amiadi/SwarmForge-Studio.git
cd SwarmForge-Studio
./install.sh                 # guided: answer a few questions (Enter = recommended)
```

or, with no questions at all:

```bash
./install.sh --answers my-answers.json --non-interactive
```

It needs Python 3.8 or newer and nothing else (no pip packages).

## What it does, in order

1. **Looks at the host.** Docker (and whether this node is a Swarm
   manager), k3s, a Kubernetes context `kubectl` can reach, Helm, openssl,
   the host's address. Only what's really there is offered as a target.
   If there's nothing, it offers to install k3s (recommended) or Docker
   from their official install scripts, only with your consent and only as
   root.
2. **Asks the questions it has to**, each with a recommended answer:
   - **DNS.** *A domain you already have* (you create two records at your
     DNS provider; the installer checks whether they resolve and tells you
     exactly what to create) **or** *the system's own DNS server* for a
     private zone such as `swarmforge.internal` (see below).
   - **TLS.** *Your own certificate* (PEM files; the installer checks it
     matches the key, covers both hostnames and isn't expired), *Let's
     Encrypt* (issued and renewed automatically), **or** *the system's own
     certificate authority*.
   - **Postgres.** *The system's own* (a container or StatefulSet with its
     own volume) **or** *your existing server* (host, port, user, TLS mode;
     the password is asked for hidden, or read from
     `SWARMFORGE_DB_PASSWORD`, and never written to the answers file).
   - **Monitoring** (on by default): Grafana's hostname (default
     `grafana.<domain>`) and how many days to keep metrics, logs and
     traces (default 14). See [the monitoring guide](../observability/README.md).
   - **System tools** (on by default): system administrators sign in to
     Grafana and the Temporal UI with their SwarmForge account, and the
     Temporal UI's hostname (default `temporal.<domain>`). See
     [the single sign-on guide](sso.md).
   - Ports (when 80/443 are taken it says by what and offers others),
     where the images come from, the Kubernetes namespace, and optionally
     the first admin's email.
   - **Invitation emails** (optional, off by default): Gmail or another
     mail server, so Zitadel can email member invitations. See
     [the email guide](email.md).
3. **Pre-flight checks**: OS, CPU, memory, disk, free ports (on the exact
   address it'll use), registry access, address ranges that would clash
   with the host's own networks, and the tools each choice needs. A failed
   check stops the installer with an explanation, before anything changed.
4. **Shows the plan** and asks for the go-ahead.
5. **Deploys**: generates every secret (strong random values, kept in
   `secrets.json`, mode 0600), sets up TLS and DNS, builds the images from
   this checkout (or uses yours from a registry), and starts the stack.
   Database creation and migrations run as part of the stack.
6. **Health check over HTTPS**: `/healthz` and `/readyz` (Postgres and
   Temporal), Zitadel, its login page and its OpenID configuration, and
   Grafana when monitoring is on, through the real entry point with the
   real certificate.
7. **First organization and admin**: Zitadel creates a short-lived
   instance-owner token on its very first start; the installer uses it once
   to run `deploy/seed_admin_org.py` (organization, project, roles, admin
   user), shows the admin's generated password **once**, and restarts the
   API with the organization's id (`SWARMFORGE_UNLIMITED_ORG_ID`).
8. **Member management**: creates the Zitadel service account the API
   uses for `/v1/members` and keeps its token valid, renewing it on a
   later run before it expires. See [the members guide](members.md).
9. **System admin API**: creates the Zitadel and Grafana service accounts
   the API uses for `/v1/admin/*` (sign-in settings, email, alert
   recipients, system administrators, workflows) and keeps their tokens
   valid. See [the admin API guide](admin-api.md).
10. **Tells you what's left for you**: trusting the CA, the DNS records or
   the DNS forwarder to add, and where the credentials are.

If a step after the start fails, it shows why (container states and the
last log lines) and **rolls back**: to the last configuration that came up
healthy, or, on a first install, it stops what it started (data volumes
are kept). On Kubernetes it saves the failing pods' logs to the install
log first, then runs `helm rollback` to the last good revision (or
`helm uninstall` on a first install).

## Choosing a target

| Target | When | How it runs |
| --- | --- | --- |
| `compose` | One server, simplest to operate | `docker compose` with `deploy/compose/docker-compose.prod.yml` |
| `swarm` | You already run Docker Swarm | The same compose files, rendered for `docker stack deploy` |
| `k3s` | **Recommended** for production on your own servers | The Helm chart in `deploy/helm/swarmforge` |
| `kubernetes` | An existing cluster (EKS, GKE, AKS, k3d, kind...) | The same Helm chart |

Every target uses **one settings source** (the answers file) and the
**same images**. The Helm chart is ready for **Argo CD**: run
`./install.sh render` to get `values.json` (no secrets in it) and a
`secret.json` for the one Kubernetes Secret the chart reads; keep the chart
and values in Git, and create the Secret with your secrets tool (Sealed
Secrets, External Secrets, ...).

## Not harming the existing network

The installer is built to leave what's already there alone:

- The stack gets its **own Docker network** (or Kubernetes namespace). On
  k3s, if the host already routes k3s's default pod/service ranges
  (10.42/10.43), it installs k3s with other ranges instead.
- It publishes only the ports you saw in the plan (HTTPS, HTTP for
  redirects and Let's Encrypt, and the DNS port for your network if you
  chose the system's DNS; on k3s and Kubernetes only if you asked for it,
  and never 53), and **checks they're free first**. It never stops or reconfigures
  anything that already uses a port.
- **Host DNS settings are never changed** (`/etc/resolv.conf`,
  systemd-resolved, your network's DNS servers). The system's own DNS
  server answers only for its own zone and never forwards or recurses, so
  it can't affect other names even if a client points at it. On k3s and
  Kubernetes it sits on the cluster's own address (a ClusterIP Service),
  never on the node's port 53: a LoadBalancer Service there would let
  k3s's ServiceLB take the host's port 53, and with it the host's own
  lookups (systemd-resolved on 127.0.0.53), and the host would stop
  resolving names.
- **Firewall rules are never changed** by the installer itself. Docker
  and k3s add their own rules for the containers they run, as they always
  do; installing either one is asked for separately.
- Changes outside the stack (installing Docker, k3s, Helm, cert-manager)
  happen only with your consent: asked interactively, or
  `allow_host_changes` / `kubernetes.install_cert_manager` set to `true`
  in the answers file.

## The system's own DNS and CA

**DNS.** A small CoreDNS server answers for the private zone with the API
and sign-in hostnames, pointing at this host. To use it, add a
*conditional forwarder* for that one zone on your network's DNS (the
installer prints the exact line for dnsmasq and Windows Server), or add
the hostnames (three with Grafana) to `/etc/hosts` on a single machine.

- **Docker:** it listens on one address you choose, port 53 by default
  (so it doesn't collide with a local resolver on 127.0.0.53). A re-run
  that adds or removes a name (Grafana, the Temporal UI, the test
  Keycloak) raises the zone's serial and restarts the DNS server, so the
  new name answers as soon as the installer ends; a re-run that changes
  nothing leaves it running.
- **k3s and Kubernetes:** it's a ClusterIP Service on port 53, on the
  cluster's own address only (the installer prints the cluster IP at the
  end). If you also want computers on your network to ask it, answer yes
  to that question (`dns.lan: true`): a second Service,
  `swarmforge-dns-lan`, answers at the node's address on **5354** by
  default, and **never on 53**. Both the installer and the chart refuse 53
  there, because k3s's ServiceLB opens a LoadBalancer port on every
  address of the node, 127.0.0.53 included, and the host would lose its
  own DNS. 5353 is avoided too: mDNS (Avahi) uses it on many Linux hosts.
  Windows Server's conditional forwarders only use port 53, so with
  Windows DNS create the records instead.
- On the node itself, use `/etc/hosts` lines. Don't point a network
  interface's DNS at the cluster IP with `resolvectl dns <interface>`:
  on a host with one interface, that interface then sends every lookup
  there, and the host stops resolving other names.
- `python3 scripts/dns_query.py <address> api.swarmforge.internal [port]`
  asks it a question from any machine that can reach it.

The installer changes none of the host's DNS settings itself.

**CA.** The installer creates a CA (kept in `certs/ca.crt` and `ca.key` in
the work directory) and a server certificate for all the hostnames (API, sign-in, Grafana), renewed by
re-running the installer when it nears expiry. **Every machine and browser
that uses SwarmForge must trust `ca.crt` once.** The installer prints how.

## The answers file

See [`answers.example.json`](answers.example.json). Anything left out takes
its default or is asked for. The installer saves the answers it used to
`answers.json` in its work directory, so a re-run is just `./install.sh`
(Enter through the questions) or `./install.sh --non-interactive`.

| Key | Values |
| --- | --- |
| `target` | `compose`, `swarm`, `k3s`, `kubernetes` |
| `host_ip` | the address the hostnames should point at |
| `dns.mode` | `existing` or `internal`; with `domain`, `api_host`, `auth_host` (default `api.<domain>`, `auth.<domain>`), and for `internal` `bind_ip` (compose) and `port` (default 53 on Docker; on k3s and Kubernetes the DNS server is a ClusterIP Service on port 53, and `port` is the network port used only with `lan: true`, default 5354, never 53) |
| `tls.mode` | `existing` (`cert_file`, `key_file`, optional `ca_file`), `letsencrypt` (`email`), `internal` |
| `postgres.mode` | `bundled` or `external` (`host`, `port`, `user`, `sslmode`; password from `SWARMFORGE_DB_PASSWORD`) |
| `ports` | `http`, `https` (Docker targets) |
| `images.source` | `build` (from this checkout) or `registry` (`api`, `worker`); `push_registry` for a remote cluster |
| `kubernetes` | `context`, `namespace`, `ingress_class`, `storage_class`, `install_cert_manager` |
| `observability` | `enabled` (default `true`), `grafana_host` (default `grafana.<domain>`), `retention_days` (default 14) |
| `system_tools` | `single_sign_on` (default `true`), `temporal_ui` (default `true`), `temporal_host` (default `temporal.<domain>`); see [the single sign-on guide](sso.md) |
| `admin` | `email`, `username` of the first SwarmForge admin (empty: the seed script's defaults) |
| `email` | invitation emails: `mode` (`none`, `gmail`, `smtp`) and its settings; see [the email guide](email.md) |
| `test_idp` | `enabled` (default `false`), `keycloak_host` (default `keycloak.<domain>`): test stand-ins for an org's own identity provider, compose and k3s/Kubernetes (not Swarm); see [the test identity providers guide](test-idp.md) |
| `signup` | `enabled` (default `false`), `kinds` (`individual`, `org`), `terms_url`, `privacy_url`, `terms_version`: people create their own account; `allowed_domains`, `blocked_domains`, `max_per_hour` (default 50): bot protection; see [the sign-up guide](signup.md) |
| `seed` | `true` to create the first organization and admin |
| `allow_host_changes` | `true` lets a non-interactive run install Docker, k3s or Helm |

## The work directory

`~/.swarmforge` by default (`--workdir` or `SWARMFORGE_WORKDIR` to change
it). **Back it up**: `secrets.json` holds the keys that encrypt stored
provider keys and connector secrets, and the CA.

| File | What |
| --- | --- |
| `answers.json` | the answers used (no secrets) |
| `secrets.json` | generated secrets, mode 0600 |
| `state.json` | first-install values, the seed result (no password), the last healthy configuration (for rollback) |
| `install.log` | every command run, with secrets redacted |
| `certs/` | TLS certificate and key; `ca.crt`/`ca.key` for the system's CA |
| `compose/`, `dns/`, `kubernetes/` | files the stack reads |

## Other commands

```bash
./install.sh status                 # what's running + one health check
./install.sh render                 # write the deployment files only
./install.sh uninstall              # remove the stack, keep the data
./install.sh uninstall --purge      # also delete the databases and volumes
./install.sh --rotate-members-token # new member-management token, old ones deleted
./install.sh --dry-run              # show the commands instead of running them
```

## k3s with no Docker on the host

The installer builds images with Docker. To build and keep them inside
k3s instead, use `scripts/k3s_deploy.sh`: see
[k3s without Docker](k3s-without-docker.md).

## Limits (what the installer can't do for you)

- **Public DNS records** live at your DNS provider. The installer checks
  them and tells you exactly what to create, but can't create them.
- **Let's Encrypt** needs both hostnames to resolve publicly to this host
  and ports 80 and 443 reachable from the internet. For a private network,
  use the system's CA or your own certificate.
- **The system's CA** must be trusted once on each client; until then,
  browsers show a warning.
- **The automatic seed** works on a fresh install only: Zitadel creates the
  one-time token on its very first start, and the token is valid for one
  day. For an instance set up before, run `deploy/seed_admin_org.py` by
  hand as its instructions describe.
- **Temporal** runs the official `temporalio/server` image. Its database
  schema is created and upgraded by a one-time job with
  `temporalio/admin-tools` (a container in compose and Swarm, an init
  container on Kubernetes), and the `default` namespace is registered once
  the server is up. Re-runs leave an up-to-date schema alone.
- **Swarm** runs on a single manager node here (bundled Postgres and
  Zitadel's bootstrap volume are local volumes, so they're placed on a
  manager). Locally built images exist only on this node; for a multi-node
  Swarm use `images.source: registry`.
- A **remote Kubernetes cluster** can't see images built on this host: set
  `images.push_registry` or use `images.source: registry`.
- **Monitoring** keeps one replica of Prometheus, Loki, Tempo and Grafana
  with local storage (on Swarm, on the manager node). It needs about 1 GB
  more memory and 10 GB more disk. Alerts reach nobody until you set a
  contact point in Grafana.

## Why Python and Helm

The installer is a POSIX `sh` wrapper around a Python package that uses
only the standard library: Python 3 is on virtually every Linux server,
which makes it possible to run on a bare host without installing anything
first, and unlike a long shell script it can be unit-tested (see
`tests/test_installer_*.py`). Compose files are the native format for
Docker and Swarm, and a Helm chart is the native format for k3s, any other
Kubernetes and Argo CD, so each target uses its own standard tool and the
installer only renders settings into them.

## How it's tested

`.github/workflows/deploy.yml` runs on every pull request that touches the
installer or deployment files: `shellcheck`, `helm lint` and `helm
template` for each option, the installer on Python 3.8, and three full
installs: Docker compose, Docker Swarm and Kubernetes (k3d, i.e. k3s in
Docker). Each uses the system's DNS and CA, checks DNS answers and HTTPS
from outside, checks the seed ran, and runs the installer a second time to
show a re-run is safe. Let's Encrypt, existing certificates, external
Postgres, real k3s on a host and installing Docker/k3s from scratch aren't
covered by CI.
