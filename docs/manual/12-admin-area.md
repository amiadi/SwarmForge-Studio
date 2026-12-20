# 12. The web interface: the admin area

**Status: in progress (stage 4).** The system area is built into the
same web interface as chapter 11, at `<api>/app/system`, and replaces
the old `/admin/deployment` page: admin mode, the search's actions, the
system overview (what needs attention, the health of every part, the
installation's use), organizations, sign-in and identity, system
administrators, system mail, monitoring, workflows, and installation and
versions. What is still to come is marked **TBD** below. Everything here
is also in the system admin API ([admin-api.md](../deployment/admin-api.md),
chapter 10), and each tool's own console is linked from the overview.

The goal: system administrators run the whole installation (Zitadel,
Temporal, Grafana and the rest) from the same interface everyone else
uses, without switching between each tool's own console.

## Who sees the admin area

Only system administrators: people with the `system_admin` role in the
platform org (chapter 6). Everyone else never sees the switch or the
system menu, and opening a system page shows a short note instead. The
API refuses every `/v1/admin/*` call from anyone else, whatever the
interface shows.

## Admin mode

A system administrator is usually also a member of an organization, and
most days works there like anyone else. So the system's powers sit
behind one switch:

- **The switch**: "System admin mode", at the top of the side menu (a
  shield icon in the narrow menu). Only system administrators have it.
- **When it's on**: the side menu gets the **System** group, its frame
  turns blue, and a blue band above every page says that what you change
  applies to the whole installation and every organization. The band's
  button, or the switch again, turns it off and goes back home.
- **Opening a system page** (from a link, the search or the old
  `/admin/deployment` address) turns admin mode on by itself.
- It is remembered on this browser only, and changes only what the
  interface shows: every API call still checks the role.

## Search and actions (Ctrl+K)

The search (⌘K on a Mac, Ctrl+K elsewhere, or **Search** in the menu)
finds pages and swarms, and also offers actions, by what you may do:
everyone gets **New run** (with edit rights), **Switch to** each other
space, dark or light theme and the other language; an org admin gets
**Invite someone to the organization**; a system administrator gets
**Enter** or **Leave system admin mode** and the system's tasks: check
the system's health, all organizations, who gets alerts, workflows
running now, failed workflows, set up system mail, add an address, and
installation versions. Choosing a system task turns admin mode on.

## Overview

`/app/system`. Top to bottom, in the order an administrator needs it:

Every system page opens with the same head: an icon in the admin blue,
what the page is for, and facts about the installation (a version, a
namespace, when it was last checked).

1. **The status line**: everything works, or how many things need
   attention, with a dot for each part of the system. Under it, **what
   needs attention**.
   Each item says what is wrong in plain words, what to do about it, and
   where there is one, a **Fix** button to the right place (Monitoring
   for an alert that fires or has no recipient, Workflows when no worker
   is taking runs). The items come from
   `GET /v1/admin/overview`: no worker taking runs, Zitadel's settings
   account missing, alerts with no recipient, no mail server, and every
   alert that fires.
2. **Service health**: one card each for the API, the database,
   Temporal, Zitadel, Grafana and system mail, with a coloured badge
   (Working, Partly working, Unavailable, Not set up), a short detail,
   **Details** (Monitoring for Grafana, Workflows for Temporal) and a link
   into the tool's own console. The page checks again every
   30 seconds; **Check again** checks now.
3. **Use**, for the last 7, 14, 30 or 90 days (in your browser's time
   zone):
   - key figures: organizations (opens the list), users, runs running
     now (opens Temporal), runs in the range, failure rate (failed out of
     finished), tokens, estimated cost, and swarms; the ones counted by
     day have a thin trend line for the range;
   - **Runs per day** (the failed part of each bar in red) and **Tokens
     per day**, each with a tooltip on hover and **Show as a table** for
     the same numbers;
   - **Busiest spaces** (organizations and personal spaces) and **Models
     in use**, with calls, tokens and estimated cost.
4. **Run the system**: a card for each system page, with what it's for.
5. **The tools themselves**: Zitadel, Grafana and the Temporal UI, which
   open with the same sign-in.

Cost is estimated from list prices, as on a run's page (chapter 11): a
local model counts 0 and a subscription isn't counted. Organization
names and the user count come from Zitadel's settings account
(`swarmforge-admin-api`); without it the page says so and shows the rest.
Statistics are counted from this server's own tables, never from what a
run read or wrote. API: `GET /v1/admin/stats?days=&tz=`.

## Organizations

`/app/system/orgs`: every organization of the installation, with its
state in Zitadel (active or deactivated), its domain, swarms, and in the
last 30 days its runs, failed runs and when it last ran. The platform
org is first and marked. Search by name, domain or id, and filter to
organizations in use, with no runs in 30 days, or deactivated. A row
opens to the organization's id (with a copy button), when it was made,
its schedules, tokens and estimated cost, and a link to the
organizations list in Zitadel's console. Personal spaces aren't
organizations and aren't listed; they count on the overview.

API: `GET /v1/admin/orgs`. *Deactivating an organization and seeing its
members from here: TBD.*

## Installation and versions

`/app/system/deployment` (the old `/admin/deployment` address sends the
browser here):

- **Versions**: what SwarmForge, Postgres, Temporal, Zitadel and Grafana
  run, next to what this SwarmForge release installs (the pins in
  `deploy/helm/swarmforge/values.yaml`, the same ones the Docker
  installer uses), marked **Same** or **Different**. A different version
  works, but isn't the one this release was tested with; re-running
  `./install.sh` lines it up and keeps your data. A part the server
  can't ask says why (for example, Zitadel's version needs its settings
  account). API: `GET /v1/admin/versions`.
- **Addresses**: the sign-in addresses the server accepts, the
  addresses Zitadel answers on (the primary one marked), and **Add an
  address**: live, with no restart, where the installation has a Zitadel
  system user; otherwise the command to run on the server, with a copy
  button. API: `GET /v1/admin/deployment`, `POST /v1/deployment/domains`.
- **The old page** link opens `/admin/deployment?classic=1`, kept for a
  server where the interface's own sign-in isn't working. A server
  without the built interface still shows the old page.

## Sign-in and identity

`/app/system/identity`: how everyone signs in, for the whole
installation (Zitadel's default rules). An organization that set its
own rules on its sign-in page (chapter 11) isn't affected.

- **Ways to sign in**, each a switch with one line on what it does:
  password sign-in, passkeys, require two-step sign-in, sign-in with
  Google or Microsoft, self-registration on Zitadel's page (not
  SwarmForge's own sign-up), and hiding "Forgot password". A change is
  saved at once; requiring two-step sign-in, opening self-registration
  and turning off passwords ask first. Turning off password sign-in is
  refused while nobody could sign in another way.
- **Sign-in providers**: the ones there are, each with **Remove** (asks
  first). **Add a provider** has two cards:
  - **Google**: the steps in Google Cloud Console (consent screen, OAuth
    client of type Web application), the redirect URI to paste with a
    copy button, and a button to Google's Credentials page.
  - **Microsoft**: the steps in the Entra admin center (new app
    registration, the Web redirect URI to paste, which ids to copy, and
    the client secret's **Value**, not its id), and **Who may sign in**:
    any work or school account, only my organization (with its tenant
    ID), work and personal, or personal only.
  - **Create a user at their first sign-in**: off, only people already
    invited can link their account; on, anyone the provider accepts gets
    a user with no role until an admin gives one.
  A provider added here goes on the sign-in page at once; try it in a
  private window. The secret goes to Zitadel and is never shown again.

API: `/v1/admin/identity`, `/v1/admin/identity/login`,
`/v1/admin/identity/providers` (chapter 6). Changes are written to the
audit log (`admin.identity.*`), without secrets.

## System administrators

`/app/system/admins`: who runs the whole installation, each with
whether they can also get into Grafana and Temporal.

- **Add a system administrator** by email: the person must be a user of
  the platform org. They get the admin mode switch at their next sign-in,
  and Grafana and Temporal access at once.
- **Take back the role** asks first, and closes their Grafana and
  Temporal access too. Your own role can only be taken back by another
  system administrator, and the last one can't be removed.
- **Line up tools access**: for when a role was changed directly in
  Zitadel; gives or takes Grafana and Temporal access to match. The
  server also does this on a timer.

API: `/v1/admin/system-admins` (chapter 6), audited as
`admin.system_admin.*`.

## System mail

`/app/system/mail`: the address invitations, password resets and
sign-in codes come from, for the whole installation (Zitadel sends
them).

- **Now**: the sender, the server, and whether it's on; **Turn off**
  asks first (invitations then go back to being handed out as links).
- **Send from where?**: three cards, each opening its own steps beside
  the form:
  - **Gmail or Google Workspace**: a separate Gmail account with 2-Step
    Verification and an app password (with a button to Google's app
    passwords page). Workspace admins may need to allow app passwords.
  - **Microsoft 365**: a mailbox with **Authenticated SMTP** turned on
    (the admin center steps, or the PowerShell line with a copy button),
    sent through `smtp.office365.com:587`. Microsoft says that at the
    end of December 2026 password sign-in to SMTP is turned off by
    default for existing tenants (an admin can still turn it back on);
    the page says so, since that is the likely reason for a refused
    password. Sending with OAuth instead is *TBD*.
  - **Another SMTP server**: Exchange on-premises, Postfix, SendGrid,
    Mailgun, Amazon SES; a relay with no password is fine.
- **Check connection** signs in to the server from SwarmForge and sends
  nothing; with an address in **Send a test email to** (your own, filled
  in), it also sends a short test email there. The answer says what went
  wrong in plain words (a refused password, a port that's closed, TLS).
  Only mail ports are allowed (25, 465, 587, 2525). Then **Save and turn
  on** (or **Save without a check**). The password goes to Zitadel and
  is never shown again; leave it empty to keep it.

The overview's "no mail server" item and the mail health card lead
here. API: `GET/PUT /v1/admin/mail`, `POST /v1/admin/mail/check`,
`POST /v1/admin/mail/disable`; all are written to the audit log
(`admin.mail.*`), without passwords.

## Monitoring

`/app/system/monitoring`: Grafana inside the system area.

- **Grafana and its data sources** (Prometheus, Loki, Tempo), each with
  a health badge; a source that fails says why on hover.
- **Right now**: six charts for the last hour, 6 hours, day or week:
  runs started and failed per minute, model tokens per minute, model
  turn time (95th percentile), API requests and API server errors per
  minute. Each has a crosshair and tooltip, and **Show as a table**.
  They are the named charts of `GET /v1/admin/monitoring/series/{name}`;
  the page never sends a query of its own.
- **Alert rules**: every rule, the firing ones first and marked red,
  with how long each has fired, its severity and summary. **Pause** asks
  first (a paused rule reaches no one), **Resume** brings it back, and
  **Open in Grafana** opens that rule.
- **Who gets alerts**: first, how alert email goes out, two cards:
  - **SwarmForge sends the emails**: through the system mail server,
    managed here with no restart. **Set up with the system mail's
    password** asks for that password once (Zitadel never gives it back;
    the server and sender come from System mail), signs in, can send a
    test email, and keeps it encrypted. It shows the sender, when the
    last alert email went out, or why it didn't. Saving system mail with
    a password sets this up too.
  - **Grafana sends by itself (backup)**: on once the installer has
    given Grafana the system mail server (on its next run after system
    mail is set). With both on, the alert that the API is down also goes
    straight from Grafana, since SwarmForge can't send that one.

  Then email addresses (one per line), a Slack incoming webhook and any
  other webhook. A webhook that is set isn't shown; leave its box empty
  to keep it, or tick **Remove**. The page says when alerts reach no one,
  when the last delivery failed and why, and when there's no way to email
  yet (then Slack and webhooks work meanwhile). More in chapter 9.

The overview's alert items and Grafana's health card lead here. Changes
are written to the audit log (`admin.monitoring.*`). More in chapter 9.

## Temporal

`/app/system/workflows` (**Temporal** in the menu): the engine every run
goes through, inside the system area. The head shows whether it works,
the server's version, the namespace and how long it keeps finished
workflows, with **Open in Temporal** for the Temporal UI. Three tabs:

**Overview**

- Key figures: workflows running now, and in the last 24 hours how many
  completed, failed, and were cancelled, terminated or timed out. Each
  opens the workflow list in that state. And how many workers are
  connected.
- **Workers**: every worker process and whether it takes workflows,
  activities or both, with when it was last seen. A red note when none
  is, since then new runs won't start.
- **The namespace**: its state, and **How long finished workflows are
  kept** (1 to 365 days); after that Temporal deletes their history,
  and the runs stay in SwarmForge.

**Workflows**

- Filter by state (running, failed, completed, cancelled, terminated,
  timed out, all), by type (`SwarmWorkflow` for runs,
  `ScheduledRunWorkflow` for a schedule firing), by the start of the
  workflow id, or with any Temporal list query (for example
  `StartTime > '2026-12-01T00:00:00Z'`). Ready searches: failed today,
  running over an hour, scheduled runs.
- 50 at a time with **More**. Each row shows its space and, where you're
  a member of that space, a link to the run's own page.
- A row opens to its facts and its **pending steps** (activities): the
  attempt out of how many, when it last started and when the next try
  is, which worker took it, and the last failure (usually why a run is
  stuck). For a step of a running workflow:
  - **Pause step**: Temporal stops retrying it without stopping the run;
    **Resume step** lets it go on, starting its attempts again.
  - **Retry now**: tries it again at once, attempts back to 1.
  These are Temporal's activity operations, a public preview that needs
  Temporal server 1.28 or later; an older server answers 501.
- **Run again from a step**: lists the points the workflow can go back
  to (each completed workflow task, newest first, with the steps the run
  started right after it). Pick one and give a reason (kept in the audit
  log). Temporal ends the current run and starts a new run with the same
  workflow id, which replays everything up to the point and runs the
  steps after it again. Tools that write outside (mail, Slack, GitHub)
  are guarded by the turn journal (chapter 11): when it's unclear whether
  a write already went out, the run stops instead of sending again.
- **Open in Temporal** (the workflow's history in the Temporal UI), and
  for a running one:
  - **Cancel**: asks the workflow to stop; the run ends as cancelled once
    its current step finishes.
  - **Terminate now**: stops it at once, mid-step; needs a reason, which
    is kept in the audit log. Only when cancelling doesn't help.

**Schedules**

Every Temporal schedule, with the swarm, schedule name and space it
belongs to, its next and last run, and whether it's on. **Run now**
fires it once, outside its timetable. Pausing and editing stay on the
swarm's page, so the swarm's own settings remain the true ones.

And back: a system administrator's run page (chapter 11) has **In system
workflows**, which opens this page at that run's workflow. API:
`/v1/admin/temporal`, `/v1/admin/workflows`, `/v1/admin/temporal/schedules`
(chapter 10).

## Integrations

`/app/system/integrations`: everything the installation connects to, in
one place.

**The system's address** comes first. Slack and Confluence send people
back to it after they approve their account, and the addresses to paste
into each service's settings hang on it. `./install.sh` sets it from the
API's name (`https://<api host>`, with the port when it isn't 443); with
nothing set the API assumes `http://localhost:8000`, and nobody can
connect. The panel shows the address in use and where it comes from
(**Set here**, **From the installation** or **Not set**), warns when
it isn't set or differs from the address you're browsing at (with **Use
this page's address**), takes other return addresses for a web
interface served from another address, and lists the redirect and events
addresses to copy into Slack and Confluence. What's set here wins over
`SWARMFORGE_PUBLIC_BASE_URL`; **Back to the installation's address**
forgets it. Change the addresses in Slack and Confluence too after
changing it. The overview lists an address that isn't set as something
that needs attention.

**Services people connect** (Slack and Atlassian Confluence). Each person
connects their own account on **Connections** (chapter 11), through one
app the system registers with the service. Here a system administrator:

- sees each service's state: **Available**, **Not set up** or **Off for
  everyone**, where its app comes from (set here, or the installation's
  environment variables), how many people connected it, and its tools;
- **Set up** or **Edit**: a guide beside the form, step by step in the
  service's own console, with the addresses and permissions to paste
  (the callback address, Slack's user token scopes and events address,
  Atlassian's scopes), then the app's client ID and secret (and Slack's
  signing secret, needed only for inbox updates). Secrets are stored
  encrypted and never shown again; leave a field empty to keep it;
- turns a service **off for everyone**: it can't be connected and its
  tools don't load in runs (a run that asks for one stops and says why),
  while saved connections stay for when it's back on;
- **Back to the environment**: forgets what was set here, so the
  `SWARMFORGE_SLACK_*` and `SWARMFORGE_ATLASSIAN_*` values apply again.

What's set here wins over the environment, and every API process reads
it again within 30 seconds.

**Slack for a whole organization** is a different thing: a bot that
starts a swarm when someone writes to it, which an organization's admin
adds under **Connections** > the organization's connections (an `xoxb-`
bot token and signing secret; chapter 7). It doesn't use the system's
Slack app, and the two can be used side by side.

**The system's own parts**: sign-in (Zitadel), durable runs (Temporal),
monitoring (Grafana), system mail and the database, each with its state
and a link to the page that manages it.

API: `/v1/admin/integrations` (chapter 10).

## Tests for the admin area

After installing or updating, as a system administrator:

1. Open `<api>/app/`, turn on **System admin mode**: the System group
   and the blue band appear. Turn it off: both go, and you're home.
2. As a user who isn't a system administrator, open `<api>/app/system`:
   a note says the page is for system admins only, and there is no
   switch in the menu.
3. On the overview, every service is **Working** on a healthy install;
   stop the worker for a minute and **Check again**: Temporal shows
   **Partly working** and the item about workers appears at the top.
4. Start a run, then check that the run shows in **Use** (runs today)
   and its organization's row in **Organizations**.
5. Open `<api>/admin/deployment`: the browser lands on **Installation
   and versions**, and every part shows **Same**.
6. On **Temporal**, open a running workflow's step and **Pause step**,
   then **Resume step**; the Temporal UI shows the step paused and then
   running again.
7. On **Integrations**, set up Slack with a test app and connect it from
   **Connections**; turn Slack off and check that **Connect** says it's
   turned off.

*Add these to chapter 15 when stage 4 is done.*
