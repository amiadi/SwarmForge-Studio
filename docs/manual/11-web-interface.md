# 11. The web interface: users and organizations

**Status: Partial.** The first part is built: signing in, switching
between spaces, swarms, runs, model keys, connections and the account
security page. The organization pages (members, tool policy, audit
log), teams, personal API keys, an organization's own identity system
and sign-up come in the next parts of stage 3, and appear in the menu
as "soon" until then. Until a page exists, the same task is done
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
four main pages on a bar at the bottom.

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
belongs to that organization on every call.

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
- the agents, in order: each has a name, a model (for example
  `openai/gpt-4o-mini` or `ollama/llama3.2`), instructions, the tools it
  may use and how many tool rounds it may take;
- the most steps a run may take.

The tool picker shows every tool the space can use. A tool the
organization's tool policy blocks is shown crossed out with the
reason, and a tool that was removed from the deployment is marked so
it can be taken off the agent.

Saving an existing swarm checks that nobody else saved it in the
meantime. If someone did, the form says so and loads their version,
so no change is lost silently. **Delete** is refused while the swarm
has runs that are still going.

## Runs

**Runs** lists every run in the space, newest first, with filters for
status, swarm, "started by me" and a search in the task. The filters
are in the page's address, so a filtered list can be bookmarked or
sent.

**New run** (or **Run** on a swarm) asks for the swarm, the task, and
which saved model key to use (the space's default if none is chosen).

A run's page follows it live: each agent starting, the model's answers,
each tool call with its arguments, result and how long it took, hand-offs
between agents, and the result or the error. If the connection drops,
the page reconnects and carries on from the last event it saw. A
finished run shows the same steps from its history. **Stop run** stops a
run that is still going, after asking.

## Model keys

**Model keys** holds the space's saved model credentials (chapter 7):

- a cloud key (OpenAI, Anthropic and the others litellm supports), or
- a self-hosted server (Ollama, vLLM) by its address.

**Check** asks the provider for its models, so a wrong key or address
shows up before a run uses it. One key can be the space's default.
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
org's own connectors (GitHub, Slack, webhooks) for reading. Changing
them is done through the API for now (chapter 10).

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

A user who signs in through another identity system (for example
Google) has no password here and the page says so.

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

`scripts/check_web.sh` runs these checks by script after an install,
in CI (compose, Swarm, k3d) and on lab-station: the page and its
security headers, a real sign-in through the installation's Zitadel,
the API calls behind each page, and the account page. *Not yet done:
a person going through the pages in a real browser.*
