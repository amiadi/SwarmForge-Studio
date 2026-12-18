# An organization's own sign-in

An org admin can connect the organization's own directory or sign-in
service, so its people sign in to SwarmForge with the account they
already have at work:

- **LDAP**: Active Directory, Samba AD, OpenLDAP or any LDAP directory.
  SwarmForge's sign-in service (Zitadel) checks the person's user name and
  password against the directory.
- **OpenID Connect (OIDC)**: Keycloak, Microsoft Entra ID, ADFS, Okta,
  Google Workspace or any OIDC provider. The person signs in on the
  provider's own page and comes back signed in.

This is per organization: what one org connects shows only on that org's
login page and never touches another org. The deployment's shared
sign-in (Google or Microsoft, set by a system admin with
`/v1/admin/identity`) stays as it is.

Everything here is under `/v1/org/identity` and needs the `admin` role in
your own organization, signed in (an admin's API key may read, not
change). It uses the Zitadel service account the installer makes for the
system admin API (`SWARMFORGE_ZITADEL_ADMIN_TOKEN_PATH`); without it,
`GET /v1/org/identity` answers `{"configured": false}` and changes answer
501. Every change and every test is written to the org's audit log
(`org.identity.provider_add`, `provider_remove`, `provider_test`,
`login_update`, `login_reset`). A bind password or client secret is passed
to Zitadel and never returned or logged.

## See what's set up

```bash
curl -H "Authorization: Bearer $TOKEN" $API/v1/org/identity
```

It shows the org (id, name, primary domain), its sign-in settings, its
own providers (servers, base DN, issuer, client id; never a secret), the
deployment's shared providers, and `sign_in_scope`: the scope a sign-in
asks for to open this org's own login page, where its providers show.

## Connect a directory (LDAP)

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  $API/v1/org/identity/providers/ldap -d '{
    "name": "Acme AD",
    "servers": ["ldaps://dc1.acme.local:636", "ldaps://dc2.acme.local:636"],
    "base_dn": "DC=acme,DC=local",
    "bind_dn": "svc-swarmforge@acme.local",
    "bind_password": "...",
    "user_filters": ["sAMAccountName", "userPrincipalName"],
    "root_ca_pem": "-----BEGIN CERTIFICATE-----\n..."
  }'
```

| Field | Meaning | Default |
| --- | --- | --- |
| `servers` | one to five `ldap://` or `ldaps://` addresses, tried in order | |
| `start_tls` | upgrade an `ldap://` connection to TLS | `false` |
| `base_dn` | where people are searched for | |
| `bind_dn`, `bind_password` | the account that searches the directory; any ordinary account may read Active Directory, so use a low-privilege service account, never a domain admin | |
| `user_object_classes` | entries that are people | `["user"]` |
| `user_filters` | attributes matched against what the person types | `["sAMAccountName", "mail"]` |
| `id_attribute` | the attribute that never changes for a person | `objectGUID` |
| `first_name_attribute`, `last_name_attribute`, `display_name_attribute`, `email_attribute`, `username_attribute` | where the person's details are | Active Directory's names |
| `root_ca_pem` | the CA that signed the directory's certificate, for `ldaps://` or StartTLS with a private CA | |
| `timeout_seconds` | per server | 10 |
| `auto_create_users` | make the person's SwarmForge account on their first sign-in | `true` |

The directory must be reachable from the sign-in service (Zitadel), not
from the person's browser. Use `ldaps://` or StartTLS outside a test
network: plain `ldap://` sends passwords unencrypted.

**Try it** with a person from the directory (nothing is created or
changed; the password isn't logged):

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  $API/v1/org/identity/providers/$ID/test -d '{"username": "alice", "password": "..."}'
```

It answers `{"ok": true, "username", "email", "display_name", ...}`, or
`{"ok": false, "reason": ...}`.

## Connect an OpenID Connect provider

First register a client at the provider for this deployment:

- confidential (with a secret), authorization code flow;
- redirect URI `https://auth.<domain>/idps/callback` (with `:<port>` when
  the HTTPS port isn't 443);
- scopes `openid profile email`.

Then:

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  $API/v1/org/identity/providers/oidc -d '{
    "name": "Acme Keycloak",
    "issuer": "https://sso.acme.com/realms/acme",
    "client_id": "swarmforge",
    "client_secret": "..."
  }'
```

`scopes` defaults to `["openid", "profile", "email"]`;
`id_token_mapping: true` reads the person's details from the ID token
(Entra ID and ADFS put them there); `auto_create_users` as for LDAP. The
issuer must be `https://`, and the sign-in service must trust its
certificate. `POST .../providers/$ID/test` with no body checks that the
sign-in service reaches the provider and answers where the sign-in would
go (`sign_in_host`).

## Who comes in, and with what role

A new provider goes on the org's login page at once. Someone who signs
in through it for the first time gets a SwarmForge account in this org
(with `auto_create_users`) but **no role**: an org admin gives them one
under **Members**. Nobody's existing account is linked automatically by
email or user name, so a provider can't take over an account.

## Turning off passwords

`PATCH /v1/org/identity/login` changes the org's own sign-in settings:

| Field | Meaning |
| --- | --- |
| `password_login` | sign in with a SwarmForge password |
| `external_login` | sign in through a provider |
| `mfa_required` | every member must set up a second factor |

The first change gives the org settings of its own, a copy of the
deployment's (with its shared providers), so nothing else changes for
its people. `DELETE /v1/org/identity/login` goes back to the
deployment's settings; the org's providers then leave its login page
until the next change.

So nobody is locked out, password sign-in can be turned off only when a
provider is on the org's login page, external sign-in stays on, and the
admin making the change has already signed in through one of the org's
providers. The usual way: sign in once through the directory (a new
account), give that account the `admin` role under Members, sign in with
it, and turn passwords off from there. Removing the last provider while
passwords are off is refused.

## Signing in as the organization

The org's own providers show on its login page, which a sign-in opens by
asking for the scope in `sign_in_scope` (`urn:zitadel:iam:org:id:<org
id>`). In the web interface, the **Sign-in** page shows the org's sign-in
link, `https://<api host>/app/?org=<org id>`. Whoever opens it gets the
org's own login page, and the browser remembers the choice for later
sign-ins; `/app/?org=` forgets it. If that sign-in fails, the error page
also offers to sign in without the organization.

## In the web interface

An org admin finds all of this under **Organization → Sign-in**
(`/app/sign-in`): the sign-in link to share, the org's directory and
providers (with **Test** for a directory, which asks for one person's
user name and password, and **Check** for an OIDC provider), forms to
connect each kind with the redirect URI to register at an OIDC
provider, and the sign-in rules (passwords, providers, two-step sign-in,
back to the defaults). The lockout guard's answer shows on the page.

People the directory created on their first sign-in, with no role yet,
show under **Members → Waiting for a role** (`GET /v1/members/without-access`),
where an admin gives each one a role (`POST /v1/members/without-access/<user id>`
with `{"role": ...}`, audited as `member.give_access`). Until then they
can sign in but see nothing.

## Trying it without a real directory

With the test identity providers on (answers `test_idp.enabled`,
[test-idp.md](test-idp.md)), connect the stack's own test domain and
realm:

- LDAP: `servers` `["ldap://samba:389"]`, `base_dn`
  `DC=ad,DC=<domain parts>`, `bind_dn` `ldapbind@ad.<domain>` with the
  password `test_idp_password_ldapbind`, `user_filters`
  `["sAMAccountName", "userPrincipalName"]`; try it as `alice`.
- OIDC: `issuer` `https://keycloak.<domain>/realms/acme`, `client_id`
  `zitadel`, `client_secret` `test_idp_keycloak_client_secret`; sign in
  as `dana`.

CI does exactly this on every change (`scripts/check_org_idp.sh`): it
connects both, signs in through the directory as alice, signs in through
Keycloak's own login form as dana, checks that passwords can't be turned
off by an admin who'd be locked out, and removes both again.

Not covered yet: a real Active Directory or Entra ID, SAML providers,
mapping directory groups to SwarmForge roles, and removing people who
left the directory (planned with deprovisioning).
