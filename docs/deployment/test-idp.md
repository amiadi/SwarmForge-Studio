# Test identity providers (Samba AD and Keycloak)

An organization can sign in to SwarmForge with its own identity provider:
Active Directory (LDAP), Entra ID, ADFS, Keycloak or another OIDC or
SAML provider. To try that without a real one, the installer can run two
**test stand-ins** as services of the SwarmForge stack itself:

| Service | Stands in for | Reached at |
| --- | --- | --- |
| `samba`: a Samba Active Directory domain controller | an on-premises Active Directory, over LDAP | `ldap://samba:389`, on the stack's private network only |
| `keycloak`: Keycloak with a test realm `acme` | an OIDC or SAML provider such as Entra ID or ADFS | `https://keycloak.<domain>`, through the stack's proxy |

They are for testing only, never for production: the passwords are
generated test passwords, Samba accepts plain LDAP binds (no TLS) on the
private network, and Keycloak runs in its development mode with an
embedded database.

## Turning them on

Off by default. In the answers file:

```json
"test_idp": {"enabled": true}
```

and run `./install.sh` again (re-runs are safe). `keycloak_host` sets
Keycloak's name (default `keycloak.<domain>`). Turning it off again
(`"enabled": false` and a re-run) removes the two containers; their data
volumes (`swarmforge_samba-data`, `swarmforge_samba-etc`,
`swarmforge_keycloak-data`) stay until you remove them.

On the compose, k3s and kubernetes targets (not Docker Swarm yet). On
Kubernetes they're part of the Helm chart (`testIdp`, template
`test-idp.yaml`): see [On Kubernetes](#on-kubernetes-k3s-helm) below.

## Nothing on the host

- No packages on the host: Samba is a small image built from
  `deploy/test-idp/samba` (Ubuntu's own Samba packages), Keycloak is the
  official `keycloak/keycloak` image.
- No host ports: Samba's LDAP, Kerberos and its own DNS are reachable only
  on the stack's private network, so nothing takes the host's port 53, 88,
  389 or 445, and the host's DNS isn't touched. Keycloak is reached
  through the stack's existing proxy, like Grafana.
- No extra privileges: Samba runs with Docker's default capabilities (no
  `--privileged`, no `CAP_SYS_ADMIN`). It keeps its file permissions in
  the `user.NTACL` extended attribute instead of `security.NTACL`, which
  would need `CAP_SYS_ADMIN`. Keycloak runs with every capability dropped.
- With the system's own DNS, the zone gets a record for
  `keycloak.<domain>`; with your own DNS, add it next to the others.
- The system's certificate covers `keycloak.<domain>` too.

Keycloak needs about 0.5-0.7 GB of memory, Samba about 0.2 GB.

## What's in them

**Samba AD**, realm `AD.<domain>` (for example `AD.SWARMFORGE.INTERNAL`),
NetBIOS name `SFTEST`, base DN `DC=ad,DC=<domain parts>`:

| User | Group | For |
| --- | --- | --- |
| `alice` | `swarmforge-admins` | an org admin |
| `bob` | `swarmforge-users` | a member |
| `carol` | `swarmforge-users` | removing or disabling someone (deprovisioning) |
| `ldapbind` | `swarmforge-service` | the account an LDAP sign-in searches the directory with |

Each has `mail` `<user>@ad.<domain>`. Users sign in to LDAP as
`<user>@ad.<domain>`. The domain administrator is `Administrator`; an
LDAP sign-in doesn't need it, because any domain user, such as
`ldapbind`, may search the directory.
The test users are created once, on the domain's first start; a later
start only puts a test user's password back to the one in `secrets.json`,
so a user you disabled or deleted stays that way.

**Keycloak**, realm `acme`, issuer `https://keycloak.<domain>/realms/acme`
(with `:<port>` when the HTTPS port isn't 443):

- users `dana` and `erin`, with email `<user>@acme.<domain>`;
- a confidential client `zitadel` for SwarmForge's sign-in service, which
  redirects only back to `https://auth.<domain>`;
- the admin console at `https://keycloak.<domain>/admin/`, user `admin`;
- SAML metadata at
  `https://keycloak.<domain>/realms/acme/protocol/saml/descriptor`. The
  realm has no SAML client: a SAML client's id is SwarmForge's entity id,
  known only once the org adds the provider, so you (or the CI check)
  create it then ([org-sign-in.md](org-sign-in.md#trying-it-without-a-real-directory)).

The realm is imported on Keycloak's first start only; changes you make in
its console stay.

## Passwords

All generated, kept in the work directory's `secrets.json` (mode 0600),
never in the answers file or printed by the installer:

| Key | Password of |
| --- | --- |
| `test_idp_password_alice`, `_bob`, `_carol`, `_ldapbind` | the Samba test users |
| `test_idp_password_dana`, `_erin` | the Keycloak test users |
| `test_idp_samba_admin_password` | Samba's `Administrator` |
| `test_idp_keycloak_admin_password` | Keycloak's console user `admin` |
| `test_idp_keycloak_client_secret` | Keycloak's client `zitadel` |

For example: `jq -r .test_idp_password_alice ~/.swarmforge/secrets.json`.

## How Zitadel reaches them

- **Samba**: at `ldap://samba:389` on the private network.
- **Keycloak**: at its public address, the same one browsers use. On a
  small network of its own between Zitadel and the proxy (`idp-test`,
  `test_idp.network`, default `172.31.250.0/28`) that name points at the
  proxy (a network alias), so nothing leaves the host. The installer
  opens only that network to Zitadel's calls to identity providers; the
  stack's other services stay closed to them
  ([org-sign-in.md](org-sign-in.md#a-provider-inside-your-network)).
  Change `test_idp.network` if that range is already used on the host.
  Zitadel trusts the system's own CA for it
  (`SSL_CERT_DIR=/swarmforge-ca`, in addition to its usual roots). With
  your own certificate, give its CA in `tls.ca_file` if Zitadel wouldn't
  trust it otherwise.

Setting an organization's identity provider in SwarmForge and signing in
"as an organization": [org-sign-in.md](org-sign-in.md).

## On Kubernetes (k3s, Helm)

The same two services, as Deployments of the chart with a volume each
(`samba-data`, `keycloak-data`, kept when the release is removed):

- **Samba** is the Service `samba` (LDAP on 389) inside the namespace,
  with no ingress and no node port. Its image is built from
  `deploy/test-idp/samba` like on compose: with `images.source: build`
  the installer builds it here and loads it into the cluster with the
  other images; with `images.source: registry` it pulls
  `swarmforge-studio-test-samba` next to the api image, with the api
  image's tag (the **Images** workflow publishes it), or
  `images.test_samba` if you set it.
- **Keycloak** is reached by browsers through the ingress at
  `keycloak.<domain>`, like Grafana. Zitadel reaches it at that same name:
  inside the Zitadel pod only (a host alias), the name points at the
  Service `keycloak-gateway`, where Keycloak serves HTTPS itself with the
  stack's certificate. The installer creates that Service before Helm, so
  its cluster address is known, and leaves only that one address out of
  Zitadel's deny list: Zitadel still can't call the cluster's other
  services. It trusts the system's own CA for it through the ConfigMap
  `swarmforge-test-idp-ca`. Turning the test IdPs off removes both again.
- The passwords and Keycloak's realm are keys of the chart's Secret
  (`test-idp-*`); with Helm alone, values.yaml's `testIdp` says what to
  put where.

```bash
# alice binds over LDAP (from inside the namespace):
kubectl -n swarmforge exec deploy/samba -- ldapwhoami -x -H ldap://127.0.0.1 \
  -D alice@ad.swarmforge.internal -w "$(jq -r .test_idp_password_alice ~/.swarmforge/secrets.json)"
# disable or delete carol (deprovisioning):
kubectl -n swarmforge exec deploy/samba -- samba-tool user disable carol
```

## Checking them

`scripts/check_test_idp.sh` checks a compose install: both services are
healthy and publish no host port; `alice` binds over LDAP on the private
network and a wrong password is refused; her mail and group are in the
directory; Keycloak's realm is served through the proxy, and on the
idp-test network at the same name with the CA Zitadel is given. CI runs it
on every compose install (`.github/workflows/deploy.yml`).

```bash
SAMBA_PASSWORD=$(jq -r .test_idp_password_alice ~/.swarmforge/secrets.json) \
SAMBA_DOMAIN=ad.swarmforge.internal \
  scripts/check_test_idp.sh https://keycloak.swarmforge.internal ~/.swarmforge/test-idp/ca \
  --cacert ~/.swarmforge/certs/ca.crt
```

## Trying deprovisioning

To see what happens when someone leaves, disable or delete `carol` in the
domain:

```bash
docker exec swarmforge-samba-1 samba-tool user disable carol
docker exec swarmforge-samba-1 samba-tool user delete carol
```

## Not yet

- Docker Swarm.
- `scripts/check_test_idp.sh` and its CI check on Kubernetes (compose only).
- LDAPS (LDAP over TLS) to Samba.
