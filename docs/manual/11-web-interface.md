# 11. The web interface: users and organizations

**Status: Partial.** Built so far: signing in, switching between
spaces, swarms (with a local server's models in a list), their
schedules, runs, model keys, connections, the account security
page, and the organization pages (members and invitations, handing
over the admin role, tool policy, audit log, and adding and removing
the organization's connections). Email tools for agents, teams and permissions, personal API
keys and an organization's own identity system come in the next parts
of stage 3. Until a page exists, the same task is done
through the API (chapter 10).

The goal: one interface where a user or an organization sets up and
uses everything, with no other console or login to visit.

## Where it is

The API serves it at `/app/` on its own address, for example
`https://api.<domain>/app/`. It needs nothing else to run: the files are
built into the API image (`web/` in the repository, built by the first
stage of the `Dockerfile`), and the API adds the security headers
(a Content-Security-Policy that allows only its own scripts and styles,
and the sign-in service).

The interface is in Hebrew (right to left) or English, with light, dark
or the system's theme. Both are in the user menu and are remembered in
the browser. It works on a phone: the menu becomes a drawer, with the
four main pages on a bar at the bottom and search apart at its end.

On a computer the side menu floats beside the page as a panel. Between
901 and 1200 pixels wide it shrinks to a strip of icons (each one's name
shows when you point at it), so the page keeps its room. The button
under the menu pins it open or closed on any width, and the choice is
remembered in the browser.

Floating surfaces, such as the phone's bottom bar and the search box,
are slightly see-through ("glass"). They turn solid when the browser
can't blur what is behind them, when the device asks for less
transparency or more contrast, or when the user sets **Transparency:
Off** in the user menu (Safari and Firefox don't pass the device's
setting to pages, so the switch is the way there). Every text color
meets WCAG AA contrast (4.5:1) in light and dark, also on glass, and the
borders of fields and buttons meet 3:1; `web/src/contrast.test.ts`
checks this in CI.

## Signing in

The interface signs in through the deployment's Zitadel, with the same
account as everywhere else: OpenID Connect with PKCE, as a public
application called **SwarmForge Web** in the main project. Where the
organization has two-step sign-in, passkeys or Google/Microsoft sign-in
turned on, Zitadel's sign-in page asks for them as usual.

- The tokens are kept in the browser tab only (session storage), so
  closing the tab signs out of the interface. There is no refresh
  token: when the access token runs out, the browser goes through
  Zitadel again, which lets the user straight back in while Zitadel's
  own session lasts.
- **Sign out** in the user menu ends the Zitadel session too.
- If sign-in isn't set up on the server, the interface says so instead
  of showing the sign-in page (see "Deploying the interface" below).
- **Signing in as an organization**: an org admin shares the link
  `/app/?org=<org id>` from the **Sign-in** page. It opens that
  organization's own sign-in page in Zitadel, with its directory or
  provider, and the browser remembers it; `/app/?org=` forgets it.

## Creating an account

When the system admin turns sign-up on ([the sign-up
guide](../deployment/signup.md)), a signed-out visitor to `/app/` sees a
welcome with two ways in: **Sign in** and **Create an account**. With
sign-up off, `/app/` goes straight to Zitadel's sign-in page as before.

`/app/signup` asks whether the account is for the person alone or for a
new organization, their first and last name, their email address, the
organization's name (for an organization), and that they accept the
terms of use and the privacy notice (each opens in a new tab). On
**Create the account** the page first solves a small puzzle from the
server, about a second of work, which keeps bots from using the form;
the button reads **Checking…** meanwhile. Where the system admin turned
on an outside check (Cloudflare Turnstile or Google reCAPTCHA), it shows
above the button and has to be completed first.

The page then only says to look in the mailbox, whether or not the
address already had an account. The invitation's link sets the
password. A taken organization name is shown under the name field. If
the terms changed while the page was open, the boxes are cleared and the
new ones are shown.

## The home page: what needs you

The home page opens with **Needs you**: the few things to act on in the
current space, most pressing first, each a link to where it's fixed.

- **A run failed** in the last week: runs you started, or of swarms you
  can edit. The first line of the error is under it.
- **A schedule was paused** because its owner may no longer run the
  swarm, or **a schedule didn't start a run** (no saved model key, the
  tool policy refused it, the previous run was still going). For people
  who can edit the swarm and whoever made the schedule.
- **Your API key expires** within two weeks, or expired in the last
  week (your own keys only).
- **A swarm has no sponsor** because its sponsor left the organization
  (org admins and the swarm's owners; not swarms that still work by
  role, from before teams).

**Clear** takes an item off your list only, in this space. A schedule
that fails again comes back. **Show cleared** brings back what you
cleared. The counters and the recent runs are below the list.
Approvals waiting for you will join this list with the approval step
before a tool runs (a later part of the plan).

## Spaces: personal and organizations

The switcher at the top of the menu lists the user's spaces:

- **Personal space**: the user's own swarms, runs, keys and
  connections. Everyone has one, with or without an organization, and
  is its admin.
- **Each organization** the user belongs to, with their role there
  (viewer, editor or admin).

The space chosen applies to every page and is remembered in the
browser. Under the hood the interface sends it to the API in the
`X-SwarmForge-Org` header (chapter 10); the API checks that the user
belongs to that organization on every call. In every space, only the
role granted in that very organization counts: an admin of one
organization is not an admin of another, even of their home
organization, and even when no space is chosen.

What a role allows:

| Role | Can |
| --- | --- |
| Viewer | See swarms, runs, model keys (without their secrets) and the org's connections |
| Editor | Also create, change and delete swarms, start runs and stop them |
| Admin | Also save, change, check and delete model keys, and the org pages in the next parts |

Pages and buttons a role can't use are hidden or greyed out, with a
line saying why. The API refuses them anyway.

## Swarms

**Swarms** lists the space's swarms. **New swarm** opens the form:

- a name and a description;
- the agents, in order: each has a name, a model, instructions, the
  tools it may use and how many tool rounds it may take;
- the most steps a run may take;
- the longest one agent turn may take, in minutes (5 unless changed): all
  of an agent's model and tool calls in one step. A slow local model
  needs more. The form shows the most this server allows, which a system
  administrator sets (`SWARMFORGE_MAX_TURN_TIMEOUT_SECONDS`, Helm
  `maxTurnTimeoutSeconds`; an hour unless changed).

When the space has a saved local server (Ollama, vLLM, under **Model
keys**), the model field is a list of the models that server offers
right now, grouped by server. Picking one saves it as
`openai/<model>`, which reaches the server through its
OpenAI-compatible API; when you run the swarm, pick that server's key.
**Another model (type it)** takes any model in litellm form,
`provider/model`, for example `anthropic/claude-sonnet-4-5` or
`ollama/llama3.2`; a name with no provider is refused, because the run
would not know where to send it. With no local server saved, the field
is a plain text box with the same rule. Editors can read the model
list; only admins can add or change keys.

The tool picker shows every tool the space can use. A tool the
organization's tool policy blocks is shown crossed out with the
reason, and a tool that was removed from the deployment is marked so
it can be taken off the agent.

Saving an existing swarm checks that nobody else saved it in the
meantime. If someone did, the form says so and loads their version,
so no change is lost silently. **Delete** is refused while the swarm
has runs that are still going.

Who sees each swarm, and how far they may go with it, is set per swarm
(chapter 6, "Teams and access to each swarm"). In an organization the
new-swarm form has an **Who reaches this swarm** section:

- **Visibility**: **Private** (the default: you, the owner team, people
  given access and the org's admins), **Whole organization** (everyone,
  at the level chosen in **Level for everyone**: View, Run, Edit, or
  by role), or **Restricted** (only people given access and you; the
  admins get in only by a logged join);
- **Owner team**: one of your teams (an admin may pick any team).
  Its members can edit the swarm and its maintainers own it.

The list marks each swarm's visibility and your level on it. A swarm
you don't reach doesn't show at all. **Run** shows from `run` up,
editing from `edit` (below that the page says you can only view it),
and **Delete** only at `own`.

A saved swarm's page has the same section, which shows your level, and
under **Why** each thing that gives it to you (a grant, being its
sponsor, the owner team, the org's default, being an admin); if your
role in the organization holds you lower, it says so. Someone at `own`
also sees:

- the visibility, the level for everyone, the owner team and the
  sponsor, to change;
- **Grants**: who was given access, at what level, until when, why and
  by whom, each with **Revoke**; expired ones are marked;
- **Give access**: to a person, a team or the whole organization, at a
  level no higher than your own, until a chosen day (or with no end
  date), with a reason;
- **Show who actually reaches it**: each person's level and where it
  comes from, and the level everyone else in the organization gets.

An org admin's **Swarms** page also lists **Restricted swarms** they
don't reach; **Join** asks for a reason, and the join is in the
**Audit log**.

A run's step-by-step trace shows only to people at `edit` and to
whoever started the run. Anyone else sees the task and the result,
with a note saying why the steps don't show, and **Stop run** shows
to them only when they started the run. **New run** offers only the
swarms you may run.

On a swarm's schedules, someone at `run` adds schedules and manages
their own, and someone at `edit` manages everyone's. Editing a
schedule someone else made offers **From now on, run this schedule as
me**: a schedule runs as whoever made it, and is paused when that
person can no longer run the swarm.

## Schedules

A saved swarm's page has a **Schedules** section: the swarm runs by
itself at the times chosen there, with a task and a model key chosen
there too. **New schedule** asks for:

- a name and the task;
- the model key (the space's default at the time it fires, if none is
  chosen);
- when: **Once** (a date and a time), **Every day** (a time), **On
  chosen days of the week** (the days, Sunday first, and a time),
  **Every month** (a day of the month and a time; a month without that
  day, such as April 31, is skipped) or **Cron expression (advanced)**
  (five fields: minute, hour, day of month, month, day of week, where 0
  is Sunday; for example `*/30 8-18 * * 0-4` is every half hour from
  8:00 to 18:00, Sunday to Thursday);
- the time zone the times are read in, the browser's by default
  (`Asia/Jerusalem` in Israel); daylight saving time is taken care of.

Each schedule shows its times in words, when it runs next (in the
browser's time zone) and its last run with that run's status. **Run
now** starts the task at once and opens the run; **Pause** and
**Resume** stop and restart it; **Edit** and **Delete** do what they
say. Viewers see the schedules without the buttons.

A run a schedule started is marked **Scheduled** in **Runs** and on its
own page, and is started as the person who made the schedule (**Run
now**: as the person who pressed it). When a schedule fires but can't
start a run, it says why under the schedule, for example no saved
model key, a tool the organization's policy now blocks, or the run it
started last time still going (that firing is skipped, so runs never
pile up). Every change to a schedule and every firing is in the
**Audit log**.

Temporal keeps the timing. If its server or every worker is down when
a schedule is due, the run still starts if they come back within 15
minutes; later than that, that firing is skipped. If Temporal can't be
reached the list says so instead of showing the next run, and saving a
schedule is refused until it can. A schedule Temporal no longer has is
marked, with a **Recreate** button. Deleting a swarm deletes its
schedules.

## Runs

**Runs** lists every run in the space, newest first, with filters for
status, swarm, "started by me" and a search in the task. The filters
are in the page's address, so a filtered list can be bookmarked or
sent.

**New run** (or **Run** on a swarm) asks for the swarm, the task, and
which saved model key to use (the space's default if none is chosen).

Before you press **Start run**, the form checks what the run would hit.
If something is missing, the button is off and **What's missing before
this can run** lists each reason: you may only view this swarm, there's
no saved model key, none is the default, the chosen key is gone, or the
organization's tool policy refuses one of the swarm's tools. Each reason
has **Fix it** when you can fix it yourself, or says whom to ask (the
swarm's sponsor, an editor, an organization admin). Every swarm you can
see is in the list, so a swarm you can't run still says why.

A run's page follows it live: each agent starting, the model's answers,
each tool call with its arguments, result and how long it took, hand-offs
between agents, and the result or the error. If the connection drops,
the page reconnects and carries on from the last event it saw. A
finished run shows the same steps from its history. **Stop run** stops a
run that is still going, after asking.

A bar at the top of a run's page stays in view while you scroll: how
many agent turns failed, the tokens the model calls used (in and out),
their estimated cost and how long the run took (or has taken so far).
The cost is an estimate from the provider's list prices: a local server
(Ollama, vLLM) costs nothing, a subscription isn't priced per call, and
a model with no known price is counted as "without a price" rather than
guessed. Under it, **Timeline by step** has a row per agent turn: who
ran it, how it ended, how many tries it took, a bar as long as its last
try took next to the others, and its tokens and cost. In the list of
events, **Failures only** keeps just the failed turns and the tool calls
that didn't succeed, and the events of a turn's earlier tries are folded
away until you ask to see them. Someone who can see a run's result but
not its steps still sees the totals.

The result sits at the top of the page, with a **Copy** button. It and
the model's answers are shown formatted: headings, lists, bold, code
blocks, quotes, tables and links (only `http`/`https`, opened in a new
tab), from the Markdown the model wrote; nothing in them runs as HTML.
Each paragraph, list or table is set right to left when it is clearly
Hebrew or Arabic and left to right when it is clearly in a Latin
script; a mixed one, such as a Hebrew sentence with English names in
it, follows its first letter. So a Hebrew answer reads from the right
and an English one from the left on the same page. The task is shown
the same way, line by line. Tool arguments and results stay as plain
left-to-right text.

Fields you type free text into (names, descriptions, an agent's
instructions, a run's or a schedule's task, searches) take the
direction of what is typed: English in a Hebrew page starts from the
left, and in a multi-line box each line follows its own first letter.
Addresses, keys, model names and other technical values are always
left to right.

## Model keys

**Model keys** holds the space's saved model credentials (chapter 7):

- a cloud key (OpenAI, Anthropic and the others litellm supports), or
- a self-hosted server (Ollama, vLLM) by its address.

**Check** asks the provider for its models, so a wrong key or address
shows up before a run uses it. A local server's address works with or
without `/v1` at the end (`http://ollama:11434` and
`http://ollama:11434/v1` both work). One key can be the space's default.
Secrets are never shown again after saving: the list shows only a hint
of the last characters. Only admins (and everyone in their personal
space) can add, change or delete keys.

## Connections

**My accounts** lists the services a user can connect their own
account to (Slack and Confluence today, chapter 7). **Connect** opens
the service's sign-in; when it sends the user back, the interface shows
which account came back and asks before keeping it. **Sync now** brings
in new updates from services that work that way, and **Disconnect**
removes the connection and its tokens. A service the deployment hasn't
been registered with shows "not set up on this server".

**Updates** lists what the connected services sent recently.

In an organization's space, **Organization connections** lists the
org's own connectors. Editors add them with **New connection**; only
admins remove them. There are four kinds:

- **GitHub**: a swarm reviews each pull request that is opened. It
  needs a GitHub token and a webhook secret (the page makes one up at
  random). After saving, the page shows the address and the secret to
  set in the repository's webhook settings.
- **Slack**: starts a swarm from Slack. It needs the Slack app's bot
  token and signing secret, and shows the address for the app's event
  settings.
- **Incoming webhook**: another system starts a swarm by sending
  `POST` with `{"task": "..."}` to an address that holds its own
  secret. The page shows the address **only once**, right after it is
  made; afterwards only its fingerprint is kept, so a lost address
  means deleting the connection and adding a new one.
- **Outgoing webhook**: the system calls an address when any run of
  the organization ends, with the run's id, status and result.

For the three kinds that start a swarm, the form also picks the model
key the runs use (the space's default when left empty). Tokens and
secrets are stored encrypted and never shown again.

## Collaboration tools

**Collaboration tools** is a group of its own in the side menu. **All
tools** shows every collaboration tool the system offers, in three
groups: the ones the user connected, the ones they can connect (with
**Connect** right on the card), and the ones a system admin hasn't set
up yet. Each connected tool also gets its own entry in the menu.

A tool's own screen is drawn to suit it: a reader for documents
(Confluence), a conversation for chat (Slack). It has three panes: the
tool's lists on the side (Confluence: **Recently updated** and
**Spaces**, where a space opens its pages; Slack: **Channels**, **Direct
messages** and **Search messages**), the items of the chosen list with a
search box, and the item itself. A Confluence page shows its text, its
details and its comments; a Slack channel or thread shows its messages
with a box to write in at the bottom.

What the user can do there follows the permissions they gave when they
connected: **New page**, **Add to the end** and **Comment** in
Confluence; **Send a message** and **Reply in thread** in Slack. If the
connection wasn't given a permission, its buttons aren't shown and the
screen says that connecting again lets the user grant it. Everything
runs as the user, only when they press a button, and each change is
written to the audit log (`collab.action`: the tool, the action and
what it was on, never the text).

**Updates** shows what changed for the user in the tool, live: Slack
sends its updates the moment they happen (when Slack can reach the
system's address), and for Confluence the screen asks every minute
while it's open. **Open my personal area** opens the user's own place
in the tool: their personal Confluence space (or Confluence's home when
they have none) and their Slack workspace.

**Jira** (with Jira Service Management) is a list of issues with their
statuses: **Assigned to me**, **Reported by me**, **Recently viewed**,
**Projects** (a project opens its issues), **Search (JQL)**, which takes
plain words or a JQL query, and **My service requests**. An issue shows
its description, details and comments; **New issue**, **Comment**,
**Change status** (from the issue's own next statuses) and **Assign to
me** act on it. **Bitbucket** lists the user's open pull requests and
their repositories (a repository opens its open pull requests); a pull
request shows its description, branches and comments, with **Comment**
and **Approve**.

**Outlook** has **Inbox** (with search), **Sent** and **Calendar: next
two weeks**; a message shows its text and who it's from and to, with
**Reply**, and **New message** and **New event** make new ones (sending
mail asks first). **OneDrive** shows **My files** (with search; a folder
opens its files), **Recent**, and **New text file**. **Teams** (work
accounts only) shows the person's chats as conversations, with a box to
write in.

An organization's admin sees **Your organization's collaboration tools**
at the bottom of **All tools**: which tools members may connect and use
in the organization's space, and the organization's own Atlassian sites
(one address per line), and for Microsoft 365 the organization's tenant,
**Approve in Microsoft** for its Microsoft admin, and, optionally, its
own Entra app. With sites set, a member's Atlassian connection
is used on one of them; one that reaches none of them is told so. What
agents may use stays in the tool policy.

Tested against simulated answers only, not yet against the real
Confluence, Jira, Bitbucket, Slack and Microsoft 365.

## Mail

**Mail** holds the mailbox the space's agents send and read mail with
(chapter 7, Email tools). An admin fills in the from address, the
password (or app password), the SMTP server and, to let agents read
mail, the IMAP server and folder, and lists the **allowed recipients**,
one address or `@domain.com` per line. Agents can't send to anyone
else. Two switches turn sending and reading on and off.

**Check connection** signs in to both servers without sending
anything and shows, for each, whether it works or what went wrong.
**Delete** removes the mailbox. The password is never shown again
after saving: the page shows only a hint, and saving without typing a
new password keeps the old one. Members who aren't admins see the
settings without being able to change them.

## Teams

**Teams**, under **Organization** in the menu, lists the
organization's teams, how many members each has, how many swarms it
owns, and whether you're in it. Everyone in the organization sees it.
An org admin makes a team with **New team** (a name and a
description) and deletes one on its page; deleting it takes away the
access given to it, and the swarms it owned are left without an owner
team.

A team's page lists its members, with its maintainers marked. Its
maintainers and the org admins rename the team, add members (an admin
picks from the organization's members; a maintainer types a user id),
make a member a maintainer or a maintainer a member, and remove
members. Anyone can leave a team. The personal space has no teams.

## The organization pages

An organization's admins see three more pages in the menu, under
**Organization**. Other members and the personal space don't (a
personal space has no members, policy or shared log); if they open the
address anyway, the page says why.

### Members and invitations

The list shows each member's name, address and role, marks "you" and
any system admin, and members who aren't active.

- **Invite**: an email address and a role (viewer, editor or admin),
  and a name if wanted. A person new to the system gets an account in
  the organization and an invitation by mail. Where the server sends
  no mail (invitations as links, see [the members guide](../deployment/members.md)),
  the page shows the invitation link to send yourself; it works once.
  Someone who already has an account in this organization just gets
  access. Someone from another organization is refused.
- **Role**: changed in place. A role change applies the next time that
  person signs in, since a signed-in browser keeps the roles it signed
  in with (chapter 6).
- **Send invitation again**, and **Remove from the organization**,
  which takes away access and keeps the account, unless "also delete
  the account" is ticked (only for an account made in this
  organization).
- **Hand over admin**: makes another member an admin, and the admin
  who hands over picks the role they keep (editor or viewer). The new
  admin is made first and the old one steps down second, so the
  organization always has an admin. The handing-over admin signs in
  again for the new role to apply; the page offers that.

An admin's own role doesn't change from the list, only by handing
over, and the last admin can't be removed or made something else. A
system admin's role is changed only by another system admin.

This page goes through Zitadel with the member management service
account. Where it isn't set up, the page says so and that, for now,
invitations and roles are handled in Zitadel's console.

Below the members, **All API keys in the organization** lists every
member's personal API keys with their owner, and an admin can revoke
any of them. Lowering a member's role here revokes their keys above the
new role; removing a member revokes all of theirs. The same happens
when the change is made in Zitadel's console instead: the key is
revoked the next time it's used, or by the hourly check of unused keys
(chapter 6).

**Waiting for a role** (shown when there's anyone in it) lists people of
the organization who signed in through its own directory or provider and
have no role yet. The admin picks a role and presses **Give role**.

### Sign-in

How the organization's people sign in ([the guide](../deployment/org-sign-in.md)):

- **The sign-in link** to share, which opens the organization's own
  sign-in page.
- **Directory and identity providers**: what's connected now. An OIDC
  or SAML provider has **Try signing in**, a real sign-in with the admin's
  own account at the provider: the browser comes back to this page, which
  shows what the provider sent (name, email, whether that person already
  has an account) or what its error most likely means. **Quick check**
  only checks that a sign-in starts there. A directory has **Test**, with
  one person's user name and password. A SAML provider's row shows the
  entity id and ACS address to register at the provider, with copy
  buttons.
- **Connect a sign-in provider**: a card for each kind: Microsoft Entra
  ID, Google Workspace, Okta, Keycloak, AD FS, Active Directory, OpenLDAP,
  and any other OpenID Connect or SAML 2.0 provider. A card opens a panel
  over the page with what's needed, the exact steps at the provider (menu
  names, a link to the right console page, the redirect address to copy),
  and a short form for the few values to bring back. Entra ID needs the
  Directory (tenant) ID, the Application (client) ID and a secret's
  Value, and has a script for Azure Cloud Shell that registers the app
  and prints all three to paste back; Active Directory needs only the
  domain name, a service account and its password; AD FS only its
  server's address. Typical mix-ups (the tenant id as the client id, the
  secret's id instead of its value) are named as they're typed. After
  **Connect** the panel offers the test sign-in. **The full form** in the
  panel has every setting of the protocol. The bind password and client
  secret are sent once and never shown again ([the
  guide](../deployment/org-sign-in.md#the-guided-way-web-interface)).
- **Sign-in rules**: password sign-in, sign-in through the directory or
  provider, and two-step sign-in for everyone. Passwords can be turned
  off only after the admin has signed in through the organization's own
  provider, so nobody gets locked out. **Back to the defaults** returns to
  the installation's rules.

### Tool policy

Which tools the organization's agents may use (chapter 8):

- **Which tools are allowed**: any tool, or only those in a list
  (`*` matches anything, for example `slack_*`), plus tools that are
  never allowed, which wins over the list. The page lists the tools
  installed now, to copy names from.
- **Capabilities no tool may have**, such as network access, writing
  in another service or starting other programs. These are what a
  tool's author declares; the server's sandbox enforces separately.
- **Limits**: the longest call to a tool and its longest output. Empty
  keeps the system's limit; these can only lower it.
- **Where network tools may connect**: no extra limit, or only the
  hosts in a list (`api.example.com`, `*.example.com`). An empty list
  blocks them all.

**Save** replaces the whole policy, and **Remove the policy** goes back
to every tool allowed. A change applies to runs that start afterwards;
a swarm that names a tool the policy refuses is refused when it is
saved.

### Audit log

Every change in the organization, newest first: when, who (by name,
for members), the action, whether it worked, and what it was about.
Filters for the action (`member.*` for everything about members), the
outcome, and a range of days stay in the address, so a filtered view
can be shared with another admin. Opening an entry shows its details,
the address and browser it came from, and its fingerprint.

**Check the log is intact** walks the whole chain (each entry is
signed together with the one before it) and shows the fingerprint of
the last entry. Keep that fingerprint outside the system, for example
in a ticket: later checks prove that nothing up to it was changed.
Reading the log and checking it are themselves recorded.

## My account

The user menu's **My account** page is the person's own security:

- **Password**: change it, with the current password.
- **Two-step sign-in with an app**: turn it on by scanning a QR code
  with an authenticator app and typing the code it shows; turn it off
  with the password.
- **Signed-in places**: the browsers and devices signed in to the
  account now, each with a **Sign out**.
- Passkeys and security keys are added in Zitadel's console, which the
  page links to.
- **API keys**: the person's own keys in the current space (name,
  prefix, role, expiry, last use) and a form to make one: a name, a
  role no higher than their own, and how many days it lasts (90 by
  default, up to 365). A new key is shown once, with **Copy** and a
  note that it won't be shown again. **Revoke** asks first. What a key
  can and can't do is in chapter 6.

A user who signs in through another identity system (for example
Google) has no password here and the page says so. The API keys
section is SwarmForge's own and shows even where the account settings
above aren't set up.

These go through the API to Zitadel's user APIs, with the member
management service account (see [the members guide](../deployment/members.md)).
Where that account isn't set up, the page says so and links to
Zitadel's console instead. These calls were tested on an installed
system (k3d on lab-station, and in CI): changing the password, refusing
a wrong current password, adding and removing an authenticator app, and
signing out a place, while another user's place is refused.

## Screenshots

Taken on an installation on lab-station with a sample user and sample
data, in Hebrew unless marked:

- [Signing in through the deployment's Zitadel](../screenshots/01-signin-he.png)
- [Home: active runs, failures this week, swarms and model keys](../screenshots/02-home-he.png)
- [Search (Ctrl+K): jump to a page, a swarm or a setting](../screenshots/03-palette-he.png)
- [Switching between the personal space and organizations](../screenshots/04-spaces-he.png)
- [The swarm list](../screenshots/05-swarms-he.png)
- [Editing a swarm's agents, models and tools](../screenshots/06-swarm-edit-he.png)
- [The run list](../screenshots/07-runs-he.png)
- [One run, with its steps as they arrive](../screenshots/08-run-he.png)
- [Model keys](../screenshots/09-keys-he.png)
- [Connections: personal Slack and Confluence accounts, and the organization's connections](../screenshots/10-connections-he.png)
- [My account: sign-in methods and signed-in places](../screenshots/11-account-he.png)
- [Home, in English](../screenshots/12-home-en.png)
- [The swarm list, in English](../screenshots/13-swarms-en.png)
- [My account, in English](../screenshots/14-account-en.png)
- [Home on a phone, with the bottom bar](../screenshots/15-home-phone-he.png)
- [Members and invitations, with the invite form open](../screenshots/16-members-he.png)
- [Handing over the organization's admin role](../screenshots/17-handover-he.png)
- [Tool policy](../screenshots/18-tool-policy-he.png)
- [The audit log, with the chain check](../screenshots/19-audit-he.png)
- [Adding an organization connection](../screenshots/20-org-connections-he.png)
- [Members and invitations, in English](../screenshots/21-members-en.png)
- [Picking an agent's model from a local server's list](../screenshots/22-model-list-he.png)
- [A run's result, formatted, in Hebrew and English blocks](../screenshots/23-run-result-he.png)
- [A swarm's schedules, with the next and last run](../screenshots/24-schedules-he.png)
- [Adding a schedule: chosen days of the week and a time](../screenshots/25-schedule-form-he.png)
- [A swarm's schedules, in English](../screenshots/26-schedules-en.png)

## Deploying the interface

### ./install.sh

Nothing to choose. After the seed, the installer registers the
**SwarmForge Web** application in Zitadel (redirect
`<api>/app/callback`, sign-out back to `<api>/app/`), keeps its client
id in `state.json` (`sso.web`) and passes it to the API as
`SWARMFORGE_WEB_CLIENT_ID`. This happens even when the single sign-on
for Grafana and the Temporal UI is turned off. When the API's address
changes, the next installer run moves the redirect.

On an install made before the interface existed, run the installer once
with an instance admin's token, as for the other sign-in applications
([the single sign-on guide](../deployment/sso.md#the-web-interface)).
Until then the interface says sign-in isn't set up.

### Helm alone

Register the application with `deploy/ensure_system_access.py --web-url
https://api.example.com --web-only` ([the single sign-on
guide](../deployment/sso.md#the-web-interface)) and put the client id it
prints in the values:

```yaml
api:
  webClientId: "<web client id>"
```

### The development stack

The interface signs in with the dev stack's login application, the one
`/admin/deployment` uses: `SWARMFORGE_WEB_CLIENT_ID` falls back to
`SWARMFORGE_ZITADEL_LOGIN_CLIENT_ID`. `deploy/ensure_login_app.py` now
registers `/app/callback` and `/app/` on it too; run it once more on a
stack set up before this (chapter 4). For working on the interface
itself, run `npm run dev` in `web/` with `SWARMFORGE_API` pointing at
the API; see `web/README.md`.

## Tests

- CI: type checks, unit and page tests (Vitest), and the production
  build, in the `web` job; the API's side (serving `/app/`, the
  configuration, the headers, the new endpoints) in the Python tests.
- After a deployment, add to chapter 15:
  1. Open `https://<api>/app/`: Zitadel's sign-in page appears, and
     after signing in the home page shows the user's name.
  2. Switch to an organization and back to the personal space: the
     swarm list changes with it.
  3. Create a small swarm, start a run with a saved key, and watch its
     steps arrive live; stop a second run while it is going.
  4. On **My account**, list the signed-in places.
  5. As an org admin, invite someone, change their role, and find
     both in the **Audit log**; check the log is intact.
  6. Add an incoming webhook, call its address with a task, see the
     run start, and remove the connection.
  7. On a swarm, add a schedule for two minutes from now with a saved
     key, see its next run, wait for the run (marked **Scheduled** in
     **Runs**), then pause it and delete it.
  8. As an admin, make a team and add an editor to it. As that
     editor, make a private swarm with the team as owner; check a
     viewer doesn't see it, give the viewer `run` until tomorrow, and
     check the viewer can run it but sees only the result, not the
     steps.

`scripts/check_web.sh` runs these checks by script after an install,
in CI (compose, Swarm, k3d) and on lab-station: the page and its
security headers, a real sign-in through the installation's Zitadel,
the API calls behind each page, a swarm's schedules (one that fires
every minute is fired by the real Temporal and handled by the worker,
then paused and deleted with its swarm), that a new swarm is private and
owned by its creator and that an editor can't make a team, the account page, and, with the same
user made an org admin, the organization pages: inviting, changing a
role, the tool policy (put back as it was), adding and removing
webhooks, the audit log and its chain, and handing over the admin
role (after which, signed in again, the former admin is an editor).
*Not yet done: a person going through the pages in a real browser.*
