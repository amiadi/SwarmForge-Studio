# 7. Models and integrations

**Status: Partial.** Saved model keys are tested end to end on a test
install with Ollama. Slack, Confluence and Jira were connected with real
accounts on an installer-made k3s system (reported by the project owner,
December 2026). A real vLLM server is not tested (see below).

## Saved model keys

An org saves its model keys once, encrypted, and runs use them without
sending a key. A user without an org saves their own. Org `admin`s
save, change and delete; every member can list them (never the key
itself, only its last four characters).

A cloud provider's key:

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "OpenAI", "kind": "api_key", "provider": "openai", "api_key": "sk-..."}' \
  $API/v1/model-credentials
```

A self-hosted, OpenAI-compatible server (vLLM, Ollama, LM Studio); the
key is optional:

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "GPU server", "kind": "local", "provider": "vllm",
       "api_base": "http://vllm-host:8010/v1"}' \
  $API/v1/model-credentials
curl -X POST -H "Authorization: Bearer $TOKEN" $API/v1/model-credentials/<id>/check
```

`check` asks the server for its model list with the saved key, to
confirm the address works from inside the installation. The first key
saved becomes the default that runs use when they name none;
`PATCH /v1/model-credentials/{id}` with `"is_default": true` changes
it. Agents name their model in litellm form: `openai/<model>`,
`anthropic/<model>`, or `openai/<served model name>` for a vLLM or
Ollama server (`ollama/<model>` also works for Ollama).

With a local server key:

- A model name with no provider (`llama3.2:latest`) is sent as
  `openai/llama3.2:latest`, the server's OpenAI-compatible API.
- The address may end in `/v1` or not. `openai/` and the other
  OpenAI-compatible prefixes get `/v1` added when the address has no
  path; `ollama/` and `ollama_chat/` use the server root, so a
  trailing `/v1` is dropped for them.
- `check` asks `{address}/v1/models` and, when that is not found,
  Ollama's own `/api/tags`.
- `GET /v1/model-credentials/{id}/models` returns the same model list
  to editors, for the model picker in the swarm editor.

Things to know:

- The worker, not your browser, connects to the model server, so the
  address must be reachable from the worker's container or pod.
- Deleting a key that a running run uses makes that run fail at its
  next agent step, with a clear error.
- A run may still send a key with the request instead; that key is
  never stored.
- Neither the key nor anything else handed to Temporal is readable
  there: a saved key travels as its id, and every payload is encrypted.

Full details: [Saved model credentials](../technical-reference.md#saved-model-credentials).

## Org connectors

An org can connect GitHub, a Slack bot, inbound webhooks (to start runs
from anything that can send an HTTP request) and outbound webhooks (a
callback when a run finishes), with `POST /v1/connections` (`editor`
or above; deleting needs `admin`). Secrets are stored encrypted. An
inbound webhook's token is shown once, when it is created.

Each kind, its fields and the webhook addresses to register on GitHub
or Slack: [Integrations](../technical-reference.md#integrations-appconnectors-apptoolspluginspy-phase-4).

## Personal connections (Slack and Confluence)

Any user can connect their own Slack or Confluence account, and their
runs then get tools that act as them in those services
([Personal service connections](../technical-reference.md#personal-service-connections-appintegrations-phase-8)).
For this, the platform needs its own registered Slack app and Atlassian
OAuth app. A system administrator sets both on **System** >
**Integrations** (chapter 12), with a guide and the addresses to paste.
The same page shows **the system's address**: each service's redirect
address is `{address}/v1/integrations/{provider}/callback`, and people
come back to that address after they connect. `./install.sh` and the
Helm chart set it from the API's name; it can also be set on that page.
The environment variables still work, and what's set on the page wins:

| Variable | What |
| --- | --- |
| `SWARMFORGE_PUBLIC_BASE_URL` | the API's public address (the installer sets it; empty means `http://localhost:8000`) |
| `SWARMFORGE_INTEGRATION_REDIRECT_ALLOWLIST` | other web pages the browser may return to, only when the web interface is served from another address |
| `SWARMFORGE_SLACK_CLIENT_ID`, `SWARMFORGE_SLACK_CLIENT_SECRET`, `SWARMFORGE_SLACK_SIGNING_SECRET` | the Slack app |
| `SWARMFORGE_ATLASSIAN_CLIENT_ID`, `SWARMFORGE_ATLASSIAN_CLIENT_SECRET` | the Atlassian app |

For Slack the guide on that page has a quicker way: **Create the Slack
app** opens Slack's "create an app" with everything already filled in
(the redirect address, each person's permissions, token rotation, and,
when the system's address is reachable from the internet, the user
events and their address), from a Slack app manifest. The admin picks a
workspace, presses **Create**, and copies the three values back. When
the system's address is internal (a private name such as
`.internal`, or a private IP), the manifest leaves out the events,
since Slack can't deliver them there.

**Atlassian** is one connection per person for every Atlassian product
the system admin ticks on the Integrations page: Confluence, Jira and
Jira Service Management. Atlassian keeps one consent per app and person,
and a new consent replaces the old one, so the one sign-in asks for
every ticked product's permissions; the Atlassian app needs those
products' APIs added under Permissions. Confluence's pages, spaces and
comments go through Atlassian's v2 API, which takes only granular
scopes (`read:page:confluence`, `read:space:confluence`,
`read:comment:confluence`, `write:page:confluence`,
`write:comment:confluence`, `read:user:confluence`, on the Confluence
API's **Granular scopes** tab), and search through CQL with the classic
`search:confluence` (**Classic scopes** tab); the Integrations page
lists them all to copy. A connection made before these were asked for
(SwarmForge before this change asked for `read:confluence-content.all`
and the like, which Atlassian's removed v1 endpoints used) keeps search
but can't open pages or list spaces: its owner connects again once, after
the admin has turned the new scopes on in the Atlassian app. Its callback address stays
`/v1/integrations/confluence/callback`, the one registered before Jira
was added. Confluence alone is ticked until an admin adds more
(`SWARMFORGE_ATLASSIAN_PRODUCTS='["confluence","jira","jsm"]'` also
works); after adding one, people who already connected connect again
once. Jira's agent tools are `jira_search`, `jira_get_issue`,
`jira_create_issue`, `jira_add_comment` and `jira_transition_issue`
(`connected:jira` in a swarm gives them all).

The Atlassian app's permissions, all of which must be turned on:

| Product | Tab in the developer console | Scopes |
| --- | --- | --- |
| Confluence | Granular scopes | `read:space:confluence`, `read:page:confluence`, `write:page:confluence`, `read:comment:confluence`, `write:comment:confluence`, `read:user:confluence` |
| Confluence | Classic scopes | `search:confluence` |
| Jira | Classic scopes | `read:jira-work`, `write:jira-work`, `read:jira-user` |
| Jira Service Management | Classic scopes | `read:servicedesk-request`, `write:servicedesk-request` |
| User identity API | | `read:me` (and `offline_access`, which every sign-in asks for) |

Atlassian leaves out any scope the app doesn't
have, without an error. So connecting asks each product once on each
site and keeps only what works. A product that doesn't work shows on
its tool's card with the scopes the app is missing. If no product
works, the sign-in fails with Atlassian's own reason. A request
Atlassian refuses gets one more try with a new token before the person
is asked to connect again.

**Connect with a personal token.** Anyone can connect their own
Atlassian account without the system admin's app. They make an API
token at id.atlassian.com, ideally with scopes for one product (the
same scopes as in the table). For Confluence and Jira in one token,
they make one without scopes. In the collaboration area they choose
**Connect with a personal token** and enter their site
(`acme.atlassian.net`), their email and the token
(`POST /v1/me/integrations/confluence/token`). Only `*.atlassian.net`
sites are accepted. The site's cloud id comes from its public
`/_edge/tenant_info`. A token with scopes is used through
`api.atlassian.com`, and one without scopes on the site's own address.
The token is stored encrypted like any other and never logged. Atlassian
tokens expire after 1 to 365 days; when one does, the person connects
again with a new one.

**Bitbucket** has its own app: an OAuth consumer in a Bitbucket
workspace's settings, with the callback
`/v1/integrations/bitbucket/callback` and the permissions account,
repository and pull requests (`SWARMFORGE_BITBUCKET_CLIENT_ID` and
`_SECRET`, or the Integrations page).

**Microsoft 365** (Outlook mail and calendar, OneDrive, and Teams chats
for work accounts) uses one Entra app for the system, registered for
**work and personal accounts**, with two web redirect addresses:
`/v1/integrations/microsoft365/callback` and `/app/collab` (where an
organization's admin comes back after approving). The Integrations page
gives a script for Azure Cloud Shell that makes it: it registers the
app, adds the Graph permissions by name, and prints the client id and a
secret (secrets last at most 24 months). Environment:
`SWARMFORGE_MICROSOFT_CLIENT_ID` and `_SECRET`.

Who signs in where: in a personal space, any Microsoft account
(`common`); in an organization's space, work accounts only
(`organizations`), or only the organization's own tenant once its admin
sets it. Since late 2025 Microsoft's default consent policy doesn't let
people approve mail, calendar and chat permissions themselves, so the
organization's Microsoft admin approves them once, from **Approve in
Microsoft** on the organization's collaboration settings. An
organization can also use its own Entra app (a script for that is on the
same page; it also grants the approval). Teams chats exist only for work
accounts. Updates (new mail) are pulled while the screen is open, since
Microsoft can only push to an address reachable from the internet.

Each person then works with the tools they connected in the web
interface's **Collaboration tools** area (chapter 11).

If **Connect** on **My accounts** says the system's address isn't set
right, the address is wrong: before this change the installer didn't set
it. Re-run `./install.sh`, or set it on the Integrations page.

Slack is supported for an organization in two ways, side by side: a bot
the organization's admin adds under the organization's connections,
which starts a swarm when someone writes to it, and each person's own
account through the system's Slack app, which gives their runs tools
that act as them.

Slack, Confluence and Jira were connected with real accounts in December
2026 (a manual check by the project owner). The automated tests still use
simulated responses, so a change on the services' side isn't caught by
CI. Bitbucket and Microsoft 365 haven't been checked with real accounts.

## Email tools

Agents can send and read mail through one mailbox that the space saves
once. An admin sets it up on the **Mail** page of the web interface
(chapter 11) or with `PUT /v1/mail-account`; every member can see it.
There is one mailbox per organization, and one per personal space.

The mailbox holds:

- the from address, a sender name, the user name (the from address
  when left empty) and the password. For Gmail and Office 365 this is
  usually an app password. The password is stored encrypted, with the
  same key ring as model keys, and only a short hint is ever shown.
- the SMTP server, its port and its encryption: `starttls` (port 587,
  the default), `tls` (port 465) or `none`.
- **Allowed recipients**: exact addresses, or `@domain.com` for a whole
  domain, matched without regard to case. An email goes out only when
  every recipient in `to` and `cc` is on the list. If even one isn't,
  nothing is sent. An empty list means the mailbox can't send at all.
- whether agents may send, and whether they may read.
- for reading: the IMAP server, its port, its encryption (`tls` on port
  993 by default) and the folder (`INBOX` by default).

**Check connection** (`POST /v1/mail-account/check`) signs in to both
servers without sending anything and opens the folder read-only, and
says which side works.

An agent gets the tools by naming them in its `tool_names`; the swarm
editor lists them with the other tools:

| Tool | What it does | Permissions |
| --- | --- | --- |
| `email_send` | Sends one plain-text email to allowed recipients: at most 20 recipients, a body of at most 100,000 characters. | `network`, `credentials`, `external_write` |
| `email_list` | Lists the newest messages in the folder: sender, subject, date and an id. Up to 20 (10 by default), optionally only unread ones or only the last few days. | `network`, `credentials` |
| `email_read` | Reads one message by its id: its headers and text (HTML is turned into text), cut at about 20,000 characters, and the names of its attachments. | `network`, `credentials` |

Reading never changes the mailbox. The folder is opened read-only and
messages are fetched without marking them as read. There are no tools
that delete, move or flag mail. The org's tool policy (chapter 8)
applies to the three tools like any other: denying `external_write`,
for example, leaves agents able to read but not send.

Every send attempt is written to the audit log as `email.send`: who
the run was, which agent, the recipients, the subject and the body's
length, but never the body. A refused send is logged as `denied` with
the reason, and a server error as `failure`.

A mail is sent once even when the agent's turn is retried. If the turn
fails after a send, for example because the next model call is rate
limited, the retry carries on after the send instead of starting the
turn over; the run's steps show "carried on where it stopped". If the
worker stopped in the middle of a send, nobody can tell whether the mail
went out, so the run stops with an error that says so instead of
sending again. This holds for every tool that declares
`external_write`, plugins included.

A run whose agent asks for an email tool fails at once, without
retrying, when the space has no mailbox saved. When sending or reading
is turned off, the tool answers the agent with a refusal instead.

## Tool plugins

Agents can use tools from separately installed Python packages that
declare a `swarmforge.tools` entry point; the worker loads them at
start. Plugin tools run in a separate, sandboxed process (chapter 8).
To add one to an installed system, build a worker image with the
package installed and point the installer at it (`images.source:
registry`). *Not described step by step yet.* See
[Integrations](../technical-reference.md#integrations-appconnectors-apptoolspluginspy-phase-4)
for how to write one.
