# Org member management

Org admins invite, re-role and remove members through the API
(`/v1/members`, `/v1/members/invitations`; see the
[technical reference](../technical-reference.md#org-members-v1members)).
The API does this in Zitadel as a service account, `swarmforge-members`,
with the instance role `IAM_USER_MANAGER`. The account's token (a
Zitadel Personal Access Token) is mounted into the API as a file, and
the API reads it on every call. Without a token, `/v1/members` answers
501 and members are managed in Zitadel's console.

The same account lets the API check a personal API key's owner in
Zitadel before the key acts, so a role lowered or a user deactivated in
Zitadel's console stops their keys too (manual chapter 6). Without it,
keys keep the role they were made with.

`deploy/ensure_members_account.py` creates the account and its token. It
is safe to run again: it finds the account it made before, keeps a token
that is still valid, and renews it 30 days before it expires.

## ./install.sh

Nothing to do. On every run, after the health check, the installer:

1. checks the current token (kept in `secrets.json` as
   `zitadel_members_token`);
2. keeps it when it's valid for more than 30 days, and otherwise makes a
   new one, valid for a year, and deletes the account's older tokens;
3. gives the API the new token and restarts it once, together with the
   seed and email steps when they changed something.

The API gets the token as a file:

| Target | Where the token is |
| --- | --- |
| compose, Swarm | `<work dir>/zitadel-members/members.pat`, mounted read-only into the api container |
| k3s, Kubernetes | key `zitadel-members-token` of the chart's Secret, mounted into the api pods; the token's id (not the token) goes into the Helm values, so a new token rolls the pods |

`./install.sh status` and the summary show how long the token is valid.

Making the account the first time needs an instance admin token. On a
fresh install the installer uses the one Zitadel writes on its very
first start (valid for one day). After that, renewing needs no admin
token: the account renews its own token while that token is still valid.

A failure here doesn't stop the install. The installer says what went
wrong, and the API keeps answering 501 on `/v1/members` until a later
run succeeds.

### Upgrading an install made before member management

Run `./install.sh` again. Zitadel's one-time admin token has expired by
then, so give it an instance admin's token for this one run:

```bash
ZITADEL_SEED_PAT=<instance admin token> ./install.sh
```

One way to get such a token, in Zitadel's console as an instance
owner: create a service user, make it an instance administrator with
the role `IAM_OWNER`, and create a Personal Access Token for it. Type the token into the command yourself;
don't save it in a file in git or send it in a chat. Later runs don't
need it.

### When the token is lost or leaked

```bash
./install.sh --rotate-members-token
```

makes a new token and deletes every other token of the account, so a
lost or leaked one stops working. It uses the current token when that's
still valid. If it isn't (for example `secrets.json` was lost or the
token expired), set `ZITADEL_SEED_PAT` for that run as above.

`SWARMFORGE_MEMBERS_RENEW_DAYS` changes how many days before expiry the
installer renews the token (default 30).

## Helm without the installer

Either put a token into the chart's Secret (`secrets.existingSecret`)
yourself, under the key `zitadel-members-token`, or let the chart keep
one:

```yaml
members:
  configure: true
  secretName: swarmforge-zitadel-members   # where the Job keeps the token
  tokenDays: 365
  renewDays: 30
```

A hook Job (`members-setup`) runs after each install and upgrade. It
creates the account if it's missing, keeps a valid token in the Secret
`secretName` (key `token`), and restarts the api Deployment when the
token changes. Its Role can read and write only that Secret and patch
only the `api` Deployment. To create the account it needs an instance
admin's token in `secrets.existingSecret` under `zitadel-admin-token`;
once the account has a token, it renews it with that token and the
admin token can be removed.

## Development stack

`scripts/dev_stack_up.sh` reminds you when the token is missing:

```bash
ZITADEL_SEED_PAT=<instance admin token> python -m deploy.ensure_members_account \
    --out .swarmforge-dev/zitadel-members/members.pat --world-readable
```

## Limits

- The token is renewed only when the installer or a Helm upgrade runs.
  Run one of them at least once a year (or set `tokenDays` higher);
  nothing renews it on a schedule.
- Creating the account needs an instance admin token, which only an
  instance owner can make.
- The API's own HTTP calls to Zitadel go to the internal address
  (`http://zitadel:8080`), with the public auth host as the Host header.
