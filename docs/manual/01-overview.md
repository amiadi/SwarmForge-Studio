# 1. The system at a glance

**Status: Ready.**

SwarmForge Studio runs teams of AI agents ("swarms") for many
organizations on one installation. This chapter names the parts an
operator deals with and who uses what.

## The parts

A full installation (`./install.sh`, chapter 3) runs these services,
each in its own container or pod, on a network of its own:

| Service | Job | Reached at |
| --- | --- | --- |
| **api** | The SwarmForge REST API (FastAPI): swarms, runs, members, model keys, connectors, the system admin API, the `/admin/deployment` page | `https://api.<domain>` |
| **worker** | Runs the agents of each swarm run, as Temporal workflows; calls the models and the tools | inside only |
| **temporal** | Durable execution: a run survives a worker crash and continues where it stopped | inside only |
| **temporal-ui** with **temporal-auth** (oauth2-proxy) | Temporal's own web UI, for system administrators only | `https://temporal.<domain>` |
| **zitadel**, **zitadel-login** | Identity: users, organizations, roles, sign-in, invitation emails | `https://auth.<domain>` |
| **postgres** | Databases `swarmforge`, `zitadel`, `temporal`, `temporal_visibility` (or your own Postgres server) | inside only |
| **proxy** (Caddy) | The one HTTPS entry point; on Kubernetes an Ingress does this | ports 443 and 80 |
| **prometheus**, **loki**, **tempo**, **grafana** | Metrics, logs, traces, and the dashboards and alerts that show them (on by default) | `https://grafana.<domain>` |
| **sso-gateway** (Caddy) | Lets Grafana and oauth2-proxy reach Zitadel from inside the stack | inside only |
| **dns** (CoreDNS) | Only with the system's own DNS zone: answers for the stack's hostnames | Docker: port 53 on one address; k3s and Kubernetes: the cluster IP, and if you ask, port 5354 on the node for your network (never the node's port 53) |
| one-time jobs | `db-init` (databases), `migrate` (SwarmForge schema), `temporal-schema`, `temporal-namespace` | run and exit |

The [README's diagram](../../README.md#how-it-works) shows how a run
flows through them, and the
[data inventory](../security/data-inventory.md) shows what each one
stores.

## Three kinds of user

| Who | What they do | How, today |
| --- | --- | --- |
| **User** | Builds swarms, starts runs or schedules them, follows them live, connects their own Slack or Confluence | The web interface at `/app` (chapter 11), or the REST API (`/v1/swarms`, `/v1/runs`, `/v1/me/...`) |
| **Org admin** (`admin` role in their organization) | Everything a user does, plus members and roles, the org's own sign-in (directory or OIDC provider), the org's model keys, connectors, tool policy and audit log | The web interface at `/app`, or the REST API (`/v1/members`, `/v1/org/identity`, `/v1/model-credentials`, `/v1/connections`, `/v1/security/...`, `/v1/audit/...`) |
| **System administrator** (`system_admin` role in the platform org) | Runs the deployment: sign-in methods, email, who else is a system administrator, alerts, Temporal and its workflows | The system admin API (`/v1/admin/*`), `/admin/deployment`, Grafana, the Temporal UI |

Org roles are `admin` > `editor` > `viewer`; each includes the ones
below it. A user who belongs to no organization still has a personal
space of their own (their own model keys, connections and tool policy).
`system_admin` is separate from the org roles and counts only in the
platform org, so a customer org's admin can't make themselves one.
Chapter 6 has the details.

All three are meant to use the same web interface once it exists
(chapters 11 and 12).

## Where things live on the host

- **The work directory**, `~/.swarmforge` by default: the installer's
  answers, the generated secrets (including the encryption keys), the
  certificates, the install log. **Back it up.** See
  [the deployment guide](../deployment/README.md#the-work-directory).
- **Data volumes** (Docker) or **PersistentVolumeClaims** (Kubernetes):
  Postgres, Zitadel's first-start files, Caddy's certificates, and the
  monitoring data.
- **The repository checkout** you ran `./install.sh` from: with
  `images.source: build` the images are built from it, so keep it, and
  update it to upgrade (chapter 13).
