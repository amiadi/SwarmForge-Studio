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
- **SAML 2.0**: Microsoft Entra ID, ADFS, Okta, Google Workspace,
  OneLogin, Keycloak or any SAML identity provider. The same as OIDC for
  the person; for providers (often ADFS and older setups) where SAML is
  what's on offer.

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
own providers (servers, base DN, issuer, client id, a SAML provider's
entity id and what to register at it; never a secret), the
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
| `id_attribute` | a text attribute that stays the same for a person | `sAMAccountName` |
| `first_name_attribute`, `last_name_attribute`, `display_name_attribute`, `email_attribute`, `username_attribute` | where the person's details are | Active Directory's names |
| `root_ca_pem` | the CA that signed the directory's certificate, for `ldaps://` or StartTLS with a private CA | |
| `timeout_seconds` | per server | 10 |
| `auto_create_users` | make the person's SwarmForge account on their first sign-in | `true` |

Every person attribute must hold text. Attributes that hold bytes, such
as `objectGUID`, `objectSid` or `thumbnailPhoto`, are refused with a 422.
The sign-in service (Zitadel, checked on v4.22.0) stores what it reads
for a person in its database as JSON, and a byte 0 in the value makes
that store fail, so that person could never sign in. For `objectGUID`
that is about one person in sixteen. `sAMAccountName` is the default id.
`userPrincipalName` works too, and OpenLDAP has `entryUUID`. If a
person's id later changes (a renamed account), they show up as a new
person to the sign-in service. A directory added
earlier with `objectGUID` keeps working for everyone else, and the
Sign-in page shows a warning on it. To move it, add the directory again
with a text id, then remove the old one.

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

## The guided way (web interface)

Under **Organization → Sign-in** (`/app/sign-in`), **Connect a sign-in
provider** shows a card for each kind the system supports:

| Card | Protocol | What the admin brings back |
| --- | --- | --- |
| Microsoft Entra ID | OIDC | Directory (tenant) ID, Application (client) ID, a client secret's **Value** |
| Google Workspace | OIDC | Client ID, Client secret |
| Okta | OIDC | Okta domain, Client ID, Client secret |
| Keycloak | OIDC | Server address, realm, Client ID, Client secret |
| AD FS | SAML | The AD FS server's address |
| Active Directory | LDAP | Domain name, a service account and its password (and the root CA, for an internal CA) |
| OpenLDAP | LDAP | Server, base DN, bind DN and password |
| OpenID Connect | OIDC | Any other provider: issuer, Client ID, Client secret |
| SAML 2.0 | SAML | Any other provider: its metadata address or file |

A card opens a panel over the page with:

1. **What you need**, in one paragraph, before anything else.
2. **The steps at the provider**, numbered, with the exact menu names,
   a link to the right console page, and copy buttons for what to paste
   there: this installation's redirect address
   (`https://auth.<domain>/idps/callback`), and for Entra ID, AD FS and
   Active Directory a ready script (below).
3. **The few values to bring back**, checked as they're typed (for
   Entra ID: a tenant id that's a domain, the tenant id pasted as the
   client id, and a secret's id pasted instead of its value are named on
   the spot). The issuer is built from them; the admin never types it.
4. **Connect**, and then **Try signing in** (a real sign-in, below) or,
   for a directory, a test with one person's user name and password. For
   SAML, the panel then shows the two addresses to register at the
   provider (for AD FS, a PowerShell script that does it).

**The full form** of each protocol stays one click away in the panel,
for settings the guide doesn't ask for (scopes, LDAP attributes, SAML
binding and NameID).

### Microsoft Entra ID

Entra ID needs **three** values, not two: the Directory (tenant) ID as
well as the Application (client) ID and the secret. The tenant id is what
keeps sign-in to the organization's own people: the issuer is
`https://login.microsoftonline.com/<tenant id>/v2.0`, and `common` or
`organizations` there would let any Microsoft account in (and the tokens
wouldn't match the issuer anyway). All three are on the app's **Overview**
page, except the secret's value, which Entra shows once.

The quick way is a script for **Azure Cloud Shell** (Bash), shown in the
panel with this installation's redirect address already in it. It:

- registers a single-tenant app (`az ad app create --sign-in-audience
  AzureADMyOrg`) with the **Web** redirect URI, the `email` optional
  claim in the ID token, and Microsoft Graph's delegated `openid`,
  `profile`, `email` and `User.Read`;
- creates its service principal and grants admin consent (or says to do
  it in the portal, for an admin without that right);
- makes a client secret for one year and prints `{"appId", "password",
  "tenant"}`.

Pasting that output into the panel fills in the three values. By hand,
the panel lists the same steps in the Entra admin center: **App
registrations → New registration** (single tenant), redirect URI type
**Web**, **Certificates & secrets → New client secret** (copy the
**Value**, not the Secret ID), **Token configuration → Add optional
claim → ID → email**, and **API permissions → Grant admin consent**.

SwarmForge then uses the generic OpenID Connect type with
`id_token_mapping` on (Entra puts the person's details in the ID token).
The secret expires (one year from the script); when it does, sign-in
through Entra stops: make a new secret, remove the provider and connect
it again.

What a failed test sign-in usually means:

| Entra error | Meaning |
| --- | --- |
| `AADSTS50011` | the redirect address isn't registered, or differs (type Web, `https://auth.<domain>/idps/callback`, with the port if it isn't 443) |
| `AADSTS7000215`, `invalid_client` | the secret is wrong or expired, or it's the Secret ID instead of the Value |
| `AADSTS700016`, `AADSTS90002` | the client id isn't an app in that tenant (client and tenant ids from different apps, or swapped) |
| `AADSTS65001` | admin consent is missing |
| `AADSTS50020`, `AADSTS50034` | the account isn't in the organization's tenant |

The panel shows the same explanations under the provider's message.

### Active Directory and AD FS scripts

The Active Directory card fills in `ldaps://<domain>:636` and
`DC=…` from the domain name (both can be changed), and gives a
PowerShell line that makes a read-only `svc-swarmforge` account. The AD
FS card asks only for the server's address (the metadata is
`https://<host>/FederationMetadata/2007-06/FederationMetadata.xml`);
once connected, it gives a PowerShell script for the AD FS server that
adds the relying party trust from this installation's metadata
(`Add-AdfsRelyingPartyTrust -MetadataUrl <sp_entity_id>`), lets everyone
sign in (narrow it to a group in AD FS afterwards), and sends the email,
name, UPN and a persistent NameID. Where AD FS doesn't trust the sign-in
service's certificate, save the metadata to a file and use
`-MetadataFile`.

## A test sign-in

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" $API/v1/org/identity/providers/$ID/sign-in-test
```

For an OIDC or SAML provider, this starts a real sign-in and answers
where to send the admin's browser: `auth_url`, or for SAML's POST binding
`form_url` and `form_fields` to post. The admin signs in at the provider
with their own account, and the sign-in service sends the browser back to
`/app/sign-in?idp_test=<id>` with `&id=<sign-in id>&token=<token>` (or
with `&error=` and `&error_description=` when it failed). Then

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  $API/v1/org/identity/providers/$ID/sign-in-test/result -d '{"intent_id": "...", "token": "..."}'
```

answers what the provider said about the person: `username`, `email`,
`display_name`, `existing_user` (whether they already have a SwarmForge
account linked to this provider) and `missing` (`email`, `name`: what the
provider didn't send). No account is made and no session opened; the
provider's tokens are never returned. The web page does both steps and
takes the token out of the address at once. Both are audited as
`org.identity.provider_test` (never with the token). The sign-in must have
gone through this provider of this organization, or the answer is
`{"ok": false}`.

This is what proves a provider works: the issuer, the client id and
secret, the redirect address and the claims. The older check
(`POST .../test` with no body, **Quick check** on the page) only shows that
the sign-in service can start a sign-in there, which also succeeds with a
wrong client id or secret.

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

The issuer is put in the form the provider's discovery document states,
from what admins usually paste, and a few mix-ups are refused with what to
do instead (`422`):

- the discovery address itself (`…/.well-known/openid-configuration`)
  becomes the issuer, since the sign-in service adds that part;
- Entra ID (`login.microsoftonline.com`, `sts.windows.net`): always
  `https://login.microsoftonline.com/<tenant id>/v2.0`, from any of its
  addresses with the tenant id; a domain or `common`/`organizations`
  instead of the tenant id, a client id that isn't a GUID or is the
  tenant id, and a secret shaped like a GUID (the Secret ID) are refused,
  and `id_token_mapping` is turned on;
- Google: `https://accounts.google.com`, and the client id must end with
  `.apps.googleusercontent.com`;
- Okta: the org's address without `-admin`, keeping `/oauth2/<server>`;
- Keycloak: cut after `/realms/<realm>`; AD FS: `https://<host>/adfs`.

The provider's listing shows which of these it is (`details.preset`:
`entra`, `google`, `okta`, `keycloak`, `adfs`, or empty).

`scopes` defaults to `["openid", "profile", "email"]`;
`id_token_mapping: true` reads the person's details from the ID token
(Entra ID and ADFS put them there); `auto_create_users` as for LDAP. The
issuer must be `https://`, and the sign-in service must trust its
certificate. `POST .../providers/$ID/test` with no body checks that the
sign-in service reaches the provider and answers where the sign-in would
go (`sign_in_host`); a [test sign-in](#a-test-sign-in) checks the rest.

## Connect a SAML provider

Add the provider first, from its metadata, then register this deployment
at the provider with the two addresses the answer gives.

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  $API/v1/org/identity/providers/saml -d '{
    "name": "Acme ADFS",
    "metadata_url": "https://adfs.acme.com/FederationMetadata/2007-06/FederationMetadata.xml"
  }'
```

| Field | Meaning | Default |
| --- | --- | --- |
| `metadata_url` | the provider's metadata address (`https://`, up to 200 characters); the sign-in service reads it once, when the provider is added | |
| `metadata_xml` | or the metadata document itself (up to 500 KB), for a provider whose metadata the sign-in service can't reach or that only offers a file | |
| `binding` | how the sign-in request reaches the provider: `redirect` or `post` | `redirect` |
| `signed_requests` | sign the sign-in requests (RSA-SHA256), for a provider that asks for it | `false` |
| `name_id_format` | which NameID to ask for: `persistent`, `email` or `transient` | `persistent` |
| `transient_mapping_attribute` | with `transient`: the attribute that identifies the person (a transient NameID changes every time) | |
| `auto_create_users` | as for LDAP | `true` |

Exactly one of `metadata_url` and `metadata_xml`. In the answer, as in
`GET /v1/org/identity`, the provider's `details` hold its entity id
(`idp_entity_id`, read from the metadata) and what to register at the
provider:

- `sp_entity_id`: this deployment's entity id (also called identifier or
  audience), `https://auth.<domain>/idps/<id>/saml/metadata`. It is also
  the address of this deployment's own metadata, which many providers can
  import instead of typing the fields;
- `sp_acs_url`: where the provider sends its answer (Assertion Consumer
  Service, reply URL), `https://auth.<domain>/idps/<id>/saml/acs`, with
  the POST binding.

The provider should sign its answers (every provider does by default),
send the person's `email` (and if it can, given and family names) as
attributes, and keep a NameID that doesn't change for the person
(`persistent`, or `email` where the email address never changes).

`POST .../providers/$ID/test` with no body starts a sign-in and answers
where it would go (`sign_in_host`), as for OIDC.

The messages of a sign-in go through the person's browser, so the
provider's sign-in page only has to be reachable from the browser. The
sign-in service itself calls the provider only to read `metadata_url`,
and that address follows the rule below for providers inside your
network; with `metadata_xml` nothing is called. The artifact binding
(where the sign-in service would call the provider back) isn't offered.

### A provider inside your network

Providers on the internet (Entra ID, Okta, Google Workspace, a Keycloak
with a public address) need nothing more. The sign-in service (Zitadel)
won't call private addresses for a provider (10.x, 172.16-31.x,
192.168.x, 100.64.x, 198.18.x, fc00::/7) nor loopback and link-local
ones, so an organization admin can't point it at the system's own
services. A provider inside your network (Keycloak, ADFS) that the
check above reports as "address is denied" (or a SAML provider whose
`metadata_url` is refused that way; `metadata_xml` needs no list) is let
in by the system
admin, at install time, for its own addresses only:

```json
"org_sign_in": {"internal_networks": ["10.20.0.15/32"]}
```

and `./install.sh` again. Each entry must be inside a private range and
no wider than /16 (IPv6: /48): list the provider's own addresses, never a
whole range that also holds this system's servers or containers. Every
other private address stays closed, loopback and link-local always. On
Kubernetes the installer puts the same list in the chart value
`zitadel.httpClientDenyList`; with the chart alone, leave the provider's
addresses out of that list yourself. A directory over LDAP isn't
affected: the sign-in service reaches it wherever it is.

An organization can use both kinds at once, for example its own
Keycloak inside the network and Entra ID for partners.

The development stack (`docker-compose.yml` at the repository root) is
open wider for now, for development and testing: its Zitadel may call any
private address, so providers on the LAN and test stand-ins work without
a list. Loopback and link-local addresses stay closed there too. This
will be narrowed to the installed system's rule in a later stage.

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
providers (each OIDC or SAML one with **Try signing in** and **Quick
check**, a directory with **Test**, which asks for one person's user name
and password), the cards that connect a new one ([the guided
way](#the-guided-way-web-interface)), and the sign-in rules (passwords,
providers, two-step sign-in, back to the defaults). The lockout guard's
answer shows on the page. When a test sign-in comes back, a panel at the
top says whether it worked and what the provider sent, or what its error
most likely means.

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
- SAML: `metadata_url`
  `https://keycloak.<domain>/realms/acme/protocol/saml/descriptor`. Then,
  in Keycloak's admin console (user `admin`, password
  `test_idp_keycloak_admin_password`), realm acme, **Clients → Create
  client**: type SAML, client ID = the provider's `sp_entity_id`, valid
  redirect URI and **Assertion Consumer Service POST Binding URL** =
  `sp_acs_url`, **Client signature required** off, and a **User
  Property** mapper for `email`. Sign in as `dana`.

CI does exactly this on every change (`scripts/check_org_idp.sh`): it
connects all three, signs in through the directory as alice, signs in
through Keycloak's own login form as dana over OIDC and again over SAML
(registering the SAML client through Keycloak's admin API), checks that
passwords can't be turned off by an admin who'd be locked out, and
removes them all again. It needs an instance admin token: use the admin
API's own account (`zitadel_admin_api_token` in `secrets.json`), as CI
does, so it also runs on an install older than a day; Zitadel's
first-start token expires a day after install (manual chapter 15).

Not covered by CI: a real Active Directory, Entra ID or AD FS (an Entra
ID tenant was connected by hand on a test install in December 2026; the
Cloud Shell and AD FS scripts haven't been run against real ones yet),
mapping directory groups to SwarmForge roles, and removing people who
left the directory (planned with deprovisioning).
