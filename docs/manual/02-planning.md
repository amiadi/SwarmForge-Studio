# 2. Planning a deployment

**Status: Ready.**

Decide these before running the installer. Each has a recommended
answer, which is what the installer offers when you press Enter.

## Hardware

The installer's pre-flight check (`installer/preflight.py`) measures
the host and stops before changing anything when it falls below the
hard minimum:

| | Hard minimum (stops) | Recommended | With monitoring (default) |
| --- | --- | --- | --- |
| CPU cores | none | 2 or more | 2 or more |
| Memory | 2.5 GB | 4 GB | 5 GB |
| Free disk | 8 GB | 20 GB | 30 GB |

These cover the platform itself. Models are separate: a self-hosted
model server (vLLM, Ollama) usually runs on its own GPU machine, and
SwarmForge only needs to reach it over the network (chapter 7).

The tool sandbox needs Linux 5.13 or later for its file rules and 6.7
or later for its network rules, on x86_64 or arm64
([tool execution](../security/tool-execution.md)). Check the worker's
host with `python -m app.security.sandbox_check` (chapter 15).

## Software on the host

- Python 3.8 or newer (the installer uses only the standard library).
- One of: Docker with Compose v2, a Docker Swarm manager, k3s, or a
  Kubernetes cluster that `kubectl` reaches. With none, the installer
  offers to install k3s or Docker, only with your consent and as root.
- Helm for the k3s and Kubernetes targets; `openssl` when the system's
  own certificate authority is used.

## Choices

| Choice | Options | Recommended |
| --- | --- | --- |
| **Target** | `compose` (one server), `swarm`, `k3s`, `kubernetes` | `k3s` for production on your own servers; `compose` for the simplest single server |
| **DNS** | `existing` (your domain; you create the records) or `internal` (the system's own DNS zone, such as `swarmforge.internal`) | `existing` when the system must be reachable from outside your network |
| **TLS** | `existing` (your certificate), `letsencrypt`, `internal` (the system's own CA) | `letsencrypt` for a public domain, `internal` for a private network |
| **Postgres** | `bundled` (the system's own) or `external` (your server) | `bundled` unless you already run and back up a Postgres server |
| **Monitoring** | on or off; how many days to keep data | on, 14 days |
| **System tools** | one sign-in for Grafana and the Temporal UI; deploy the Temporal UI | both on |
| **Invitation emails** | none (links), Gmail, another SMTP server | Gmail or your SMTP server, so invitations arrive by email |

[The deployment guide](../deployment/README.md#choosing-a-target)
explains each target and option, and
[the answers file table](../deployment/README.md#the-answers-file)
lists every key.

## Hostnames

The system uses up to four hostnames under one domain, all pointing at
the same address:

| Host | Default | Needed |
| --- | --- | --- |
| API | `api.<domain>` | always |
| Sign-in | `auth.<domain>` | always |
| Grafana | `grafana.<domain>` | with monitoring |
| Temporal UI | `temporal.<domain>` | with the Temporal UI |

With your own domain, create an `A` record for each at your DNS
provider; the installer prints the exact list and checks that they
resolve. Let's Encrypt also needs them to resolve publicly to the host,
with ports 80 and 443 reachable from the internet.

## The first admin

The installer creates the platform organization, the SwarmForge project
and its roles, and a first admin who is both the org's `admin` and a
system administrator. **Give this admin's email and username**
(interactively, or `admin.email` and `admin.username` in the answers
file). If you leave them empty, `deploy/seed_admin_org.py`'s built-in
defaults are used, which are the project maintainer's own account, not
yours.

The admin's generated password is shown **once**, at the end of the
install, and must be changed at first sign-in.

## Secrets you'll be asked for

Only these, and never written to the answers file:

- An external Postgres password (`SWARMFORGE_DB_PASSWORD`, or typed
  hidden).
- A mail server password for invitation emails
  (`SWARMFORGE_SMTP_PASSWORD`, or typed hidden). For Gmail this is an
  app password; see [the email guide](../deployment/email.md).
- For installs made before a feature existed, an instance admin's
  Zitadel token once (`ZITADEL_SEED_PAT`); see chapter 13.

Everything else (database password, encryption keys, client secrets,
Grafana's admin password) is generated and kept in `secrets.json` in
the work directory.
