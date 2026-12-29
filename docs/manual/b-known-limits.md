# Appendix B. Known limits and what hasn't been tested

A list in one place, so nothing here is a surprise on a real
deployment. Each item links to where it's explained. Remove an item in
the same pull request that tests or fixes it.

## Not tested yet

| Item | Where |
| --- | --- |
| Let's Encrypt certificates on a real server | [Deploying](../deployment/README.md#how-its-tested), chapter 5 |
| Your own certificate (`tls.mode: existing`) | [Deploying](../deployment/README.md#how-its-tested) |
| An external Postgres server | [Deploying](../deployment/README.md#how-its-tested) |
| k3s on a real host (including that the host still resolves names with the system's DNS as a ClusterIP), and installing Docker or k3s from scratch | [Deploying](../deployment/README.md#how-its-tested) |
| Upgrading an install made with an older version | chapter 13 |
| Restoring from a backup | chapter 13 |
| Rotating encryption keys on an installed system | chapter 8 |
| Renewing the one-year service tokens after a real year | [Members](../deployment/members.md#limits) |
| Alert delivery to real recipients (email, Slack) | chapter 9 |
| A real vLLM server (Ollama was tested) | chapter 7 |
| Bitbucket and Microsoft 365 connections against the real services (Slack, Confluence and Jira were connected by hand with real accounts in December 2026; no automated test does it) | chapter 7 |
| The email tools against real mail servers (Gmail and Office 365 app passwords included); they are tested against simulated SMTP and IMAP servers | chapter 7 |
| Google and Microsoft sign-in against the real services | chapter 6 |
| The tool sandbox inside Docker's and Kubernetes' default security profiles, and on Linux older than 6.7 | chapter 8, [tool execution](../security/tool-execution.md) |
| Publishing images and the Helm chart on a real version tag | chapter 3 |
| Getting an API token on an installed system through a login app of your own | chapter 6 |
| Using the web interface by hand in a real browser (the install check signs in and calls each page by script) | chapter 11 |
| Schedules across a daylight saving time change, and over days of uptime (CI and the test install checked minutes) | chapter 11 |
| A role change, removal or admin handover reaches a person already signed in only when they sign in again (their token keeps its roles until it expires) | chapter 6, chapter 11 |

## Missing today

| Item | Planned in |
| --- | --- |
| An organization's own identity system, sign-up | stage 3, chapter 11 |
| The admin area in the same interface, replacing `/admin/deployment` | stage 4, chapter 12 |
| Installer and Helm settings for personal connections (Slack and Atlassian apps) | chapter 7 |
| Installer and Helm settings for most API and worker tuning variables | chapter 8 |
| Grafana's own mail server, needed for email alert recipients | chapter 9 |
| Built-in backups | chapter 13 |
| A job that keeps the audit chain's head outside the system | chapter 8 |
| Retention jobs for runs and live run events | chapter 13 |
| Creating organizations without Zitadel's console | chapter 10 |
| Billing, usage dashboards, onboarding, a developer portal | Phase 7, chapter 16 |
| Usage and quotas per team, a notice when a run fails, exporting and deleting a user's or an org's data, an accessibility (WCAG) check of the web interface | after stage 3, [ROADMAP.md](../../ROADMAP.md#phase-7--productization) |

## Design limits

- A swarm has at most 50 schedules. A schedule fires as the person who
  made it, a firing more than 15 minutes late is skipped, and so is a
  firing while the schedule's last run is still going (chapter 11).
- Teams are flat (no team inside a team), the sponsor is one person, a
  restricted swarm has no separate member role, and there are no guest
  accounts. An org admin joining a restricted swarm is recorded but
  needs no second person's approval (chapter 6).
- Without the member management service account, a schedule's firing
  can't ask Zitadel for its owner's role and takes it to be `editor`.
  A schedule whose maker reached a private swarm only as an admin is
  then paused at its next firing (chapter 6).
- Deleting a swarm needs `own`. On swarms made before teams, an
  `editor` could delete and now can't; an `admin` can (chapter 6).
- A team maintainer who isn't an org admin adds members by user id,
  because only admins may list the organization's members; the
  interface shows ids rather than names to them (chapter 11).
- A personal API key's role is fixed when it's made. A change made
  directly in Zitadel's console (a lower role, a deactivated or deleted
  user) stops the key on its next use, or within about a minute when
  Zitadel's answer was kept (`SWARMFORGE_API_KEY_OWNER_CHECK_SECONDS`);
  an unused key is caught by the hourly check once it has been idle for
  72 hours. Without the member management service account
  (`SWARMFORGE_ZITADEL_API_TOKEN_PATH`) nothing can be checked and a
  key keeps its role until it is revoked or expires; the API logs a
  warning at start. When Zitadel can't be reached and no answer from
  the last 10 minutes is kept, a request with a key gets 503. A key has no narrower
  permissions than its role (no per-swarm or per-endpoint scopes), acts
  in one space only, and can't list the spaces with `GET /v1/me/orgs`
  (chapter 6).
- The email tools use one mailbox per organization or personal space,
  sign in with a password or app password only (no OAuth2 or XOAUTH2),
  and send plain text without attachments (chapter 7).
- Monitoring runs one replica of each part with local storage; not
  highly available ([monitoring](../observability/README.md#not-covered-yet)).
- Swarm installs run on a single manager node
  ([deploying](../deployment/README.md#limits-what-the-installer-cant-do-for-you)).
- Rate limits are counted in each API process's memory, so several
  replicas each count separately
  ([technical reference](../technical-reference.md#api--saas-layer-appapi)).
- Temporal's metadata (workflow ids, activity names, timings) isn't
  encrypted, only its payloads
  ([threat model](../security/overview.md#known-limits)).
- The tool sandbox is not a virtual machine
  ([threat model](../security/overview.md#known-limits)).
- Removing someone's role reaches Grafana and the Temporal UI at their
  next sign-in, up to 8 hours later ([single sign-on](../deployment/sso.md#known-limits)).
