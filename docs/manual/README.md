# SwarmForge Studio operations manual

This manual is for the people who deploy and run a SwarmForge Studio
installation: the operator who installs it, the system administrators
who run it, and the organization admins who set up their own teams on
it. It covers deployment, configuration, day-to-day administration,
maintenance and the tests to run after a deployment.

It's a guide, not a second reference. Where a topic already has its own
document (the installer, email, single sign-on, security, monitoring),
the chapter here says what to do and when, and links there for the
details. When this manual and a linked document disagree, the linked
document and the code win; please open an issue.

## Where the product is heading, and where it is now

The goal is **one web interface**. A user or an organization sets up
everything they need in it, and a system administrator uses the same
interface, with an extra admin area for the deployment itself (Zitadel,
Temporal, Grafana and the rest), without moving between each tool's own
console and login.

Today the server side of that is built, and the interface is being
built in parts:

- Users and org admins work in the web interface at `<api>/app/`
  (chapter 11): swarms (with the models of a saved Ollama or vLLM
  server in a list), their schedules, runs, model keys, connections,
  the mailbox agents send and read mail with, their own account and
  personal API keys, and the organization's members (with every
  member's API keys), tool policy and audit log. The REST API (`/v1/*`) does the same and more.
- System administrators work in the same interface in admin mode
  (`<api>/app/system`, chapter 12): what needs attention, the health of
  every part, the installation's use, organizations, versions and
  addresses. The rest of the system admin API (`/v1/admin/*`), Grafana
  and the Temporal UI open with one SwarmForge sign-in.
- The rest of stage 3 (teams and per-swarm permissions, an
  organization's own identity system, sign-up)
  and the admin area in the same interface (stage 4) are next. Their chapters exist below
  and are marked **TBD**; each will be filled in when its stage is
  done, and the API steps in other chapters will then point to the
  screens.

## Status marks

Each chapter starts with one of these:

| Mark | Meaning |
| --- | --- |
| **Ready** | Describes what exists and has been tested (in CI or on a test install) |
| **Partial** | Usable, but parts are untested or still missing; the chapter says which |
| **TBD** | The stage it describes isn't done yet. The chapter holds its outline only |

Anything not checked on a real deployment is marked *untested* where
it appears, and collected in [Appendix B](b-known-limits.md).

## Contents

### Part I. Overview

1. [The system at a glance](01-overview.md) (Ready): parts, who does
   what, the three kinds of user.

### Part II. Deployment

2. [Planning a deployment](02-planning.md) (Ready): hardware, target
   platform, DNS, TLS, Postgres, the first admin.
3. [Installing with ./install.sh](03-installing.md) (Partial): a guided
   or unattended install, what it does, what's left for you, Helm and
   Argo CD.
4. [The development stack](04-dev-stack.md) (Ready): Docker Compose on
   one machine for development and evaluation.
5. [Going live on a real server with a domain](05-production-server.md)
   (**TBD**, stage 5).

### Part III. Configuration

6. [Identity, sign-in and access](06-identity-and-access.md) (Ready):
   Zitadel, roles, system administrators, sign-in methods, one sign-in
   for the system tools, invitation emails.
7. [Models and integrations](07-models-and-integrations.md) (Partial):
   saved model keys (cloud and self-hosted), org connectors, personal
   connections to Slack and Confluence, tool plugins.
8. [Security settings](08-security.md) (Ready): encryption keys, tool
   policy, the tool sandbox, the audit log.
9. [Monitoring and alerts](09-monitoring.md) (Partial): Grafana,
   dashboards, alert recipients, retention.

### Part IV. Administration

10. [Administering organizations and the system](10-administration.md)
    (Ready, through the API): members and roles, swarms and runs, the
    system admin API.
11. [The web interface: users and organizations](11-web-interface.md)
    (Partial, stage 3): signing in, spaces, swarms, runs, model keys,
    connections, account security.
12. [The web interface: the admin area](12-admin-area.md) (**in
    progress**, stage 4).

### Part V. Maintenance

13. [Routine maintenance](13-maintenance.md) (Partial): status,
    upgrades, tokens and certificates that expire, key rotation,
    backups, retention, uninstalling.
14. [Troubleshooting](14-troubleshooting.md) (Ready): common errors and
    where to look.

### Part VI. Testing

15. [Tests after a deployment](15-post-deployment-tests.md) (Partial):
    a checklist from health checks to a full swarm run, with the
    scripts CI uses.

### Part VII. Productization

16. [Billing, usage and onboarding](16-productization.md) (**TBD**,
    Phase 7).

### Appendices

- [A. Where each setting is documented](a-settings-index.md)
- [B. Known limits and what hasn't been tested](b-known-limits.md)

## Keeping this manual current

When a stage or phase is finished, the pull request that finishes it
also fills in its TBD chapter, changes its status mark here, and
removes from Appendix B whatever it tested.
