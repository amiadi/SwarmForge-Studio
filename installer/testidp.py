"""Test identity providers (answers["test_idp"]): a Samba Active
Directory domain controller and a Keycloak server, run as services of
the SwarmForge stack itself, so an org's own sign-in (LDAP and OIDC) can
be tried without a real Active Directory or Entra ID.

They are stand-ins for testing, not for production:

- off unless `test_idp.enabled` is true;
- on the compose, k3s and kubernetes targets (not Swarm);
- nothing on the host: no packages, and no host ports. Samba (LDAP on
  389, its own DNS on 53) is reached only on the stack's private network.
  Keycloak is reached by browsers through the stack's own proxy, at
  keycloak.<domain>, like the other hosts;
- the test users' passwords are generated, kept in secrets.json, and
  passed to the containers in their environment.

Samba runs with Docker's default capabilities: it keeps its file
permissions (NT ACLs) in an extended attribute in the `user.` namespace
instead of `security.`, which would need CAP_SYS_ADMIN.
"""

from __future__ import annotations

import json
import secrets as pysecrets

from installer import config

# The Samba domain's test users: (login, first name, last name, group).
# carol is there to be disabled or removed when trying deprovisioning;
# ldapbind is the account an LDAP sign-in searches the directory with
# (any domain user may read it), so no admin password goes to Zitadel.
SAMBA_USERS = (
    ("alice", "Alice", "Admin", "swarmforge-admins"),
    ("bob", "Bob", "User", "swarmforge-users"),
    ("carol", "Carol", "Leaver", "swarmforge-users"),
    ("ldapbind", "LDAP", "Bind", "swarmforge-service"),
)
SAMBA_BIND_USER = "ldapbind"
# The Keycloak realm's test users: (login, first name, last name).
KEYCLOAK_USERS = (
    ("dana", "Dana", "Admin"),
    ("erin", "Erin", "User"),
)
KEYCLOAK_REALM = "acme"
KEYCLOAK_CLIENT_ID = "zitadel"
SAMBA_NETBIOS = "SFTEST"

SAMBA_ADMIN_KEY = "test_idp_samba_admin_password"
KEYCLOAK_ADMIN_KEY = "test_idp_keycloak_admin_password"
KEYCLOAK_CLIENT_SECRET_KEY = "test_idp_keycloak_client_secret"


def user_password_key(login: str) -> str:
    return f"test_idp_password_{login}"


def secret_names() -> list[str]:
    return [
        SAMBA_ADMIN_KEY,
        KEYCLOAK_ADMIN_KEY,
        KEYCLOAK_CLIENT_SECRET_KEY,
        *[user_password_key(u[0]) for u in SAMBA_USERS + KEYCLOAK_USERS],
    ]


def generate_password() -> str:
    """Meets Active Directory's and Keycloak's default complexity rules
    (upper, lower, digit, symbol) and is safe in an env file."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
    return "Sf-" + "".join(pysecrets.choice(alphabet) for _ in range(20)) + "-7q"


def ensure_secrets(secrets: dict[str, str]) -> bool:
    """Adds any missing test-IdP secret. Returns whether it added one
    (the caller saves secrets.json)."""
    added = False
    for name in secret_names():
        if not secrets.get(name):
            secrets[name] = generate_password()
            added = True
    return added


def base_domain(answers: dict) -> str:
    """The internal zone, or else the API name without its first label."""
    dns = answers.get("dns") or {}
    if dns.get("mode") == "internal" and dns.get("domain"):
        return str(dns["domain"]).lower().rstrip(".")
    return str(dns.get("api_host") or "").split(".", 1)[-1].lower().rstrip(".")


def samba_realm(answers: dict) -> str:
    """The Samba domain's Kerberos realm, e.g. AD.SWARMFORGE.INTERNAL."""
    return f"ad.{base_domain(answers)}".upper()


def samba_base_dn(answers: dict) -> str:
    return ",".join(f"DC={part}" for part in samba_realm(answers).lower().split("."))


def keycloak_issuer(answers: dict) -> str:
    return f"{config.keycloak_url(answers)}/realms/{KEYCLOAK_REALM}"


def keycloak_site(answers: dict) -> str:
    """The proxy's site addresses for Keycloak: its name, and also
    name:port when the public HTTPS port isn't 443, so Zitadel (inside the
    private network, where the proxy listens on 443) reaches the issuer at
    the same URL browsers use."""
    host = config.keycloak_host(answers) or ""
    port = config.public_https_port(answers)
    return host if port == 443 else f"{host}, {host}:{port}"


def compose_env(answers: dict, secrets: dict) -> dict[str, str]:
    """What deploy/compose/docker-compose.test-idp.yml reads."""
    env = {
        "SWARMFORGE_KEYCLOAK_HOST": config.keycloak_host(answers) or "",
        "SWARMFORGE_KEYCLOAK_SITE": keycloak_site(answers),
        "SWARMFORGE_KEYCLOAK_URL": config.keycloak_url(answers),
        "SWARMFORGE_TEST_IDP_NETWORK": config.test_idp_network(answers),
        "SWARMFORGE_TEST_IDP_KEYCLOAK_ADMIN_PASSWORD": secrets[KEYCLOAK_ADMIN_KEY],
        "SWARMFORGE_TEST_IDP_SAMBA_REALM": samba_realm(answers),
        "SWARMFORGE_TEST_IDP_SAMBA_DOMAIN": SAMBA_NETBIOS,
        "SWARMFORGE_TEST_IDP_SAMBA_ADMIN_PASSWORD": secrets[SAMBA_ADMIN_KEY],
        "SWARMFORGE_TEST_IDP_SAMBA_USERS": samba_users_spec(),
    }
    for login, *_ in SAMBA_USERS:
        env[f"SWARMFORGE_TEST_IDP_PASSWORD_{login.upper()}"] = secrets[user_password_key(login)]
    return env


# -- Kubernetes (the chart's templates/test-idp.yaml) ----------------------
# Zitadel reaches Keycloak at its public name, the same URL browsers use
# (an OIDC issuer must match). On Kubernetes that name points, inside the
# Zitadel pod only (hostAliases), at this Service, which the installer
# creates itself (kubectl, before Helm) so its cluster address is known
# when the deny list Zitadel gets is worked out: Zitadel may call that one
# address and still none of the cluster's other services. Keycloak serves
# HTTPS there itself, with the stack's own certificate.
KEYCLOAK_GATEWAY_SERVICE = "keycloak-gateway"
KEYCLOAK_HTTPS_PORT = 8443
CA_CONFIGMAP = "swarmforge-test-idp-ca"
# The Samba image for Kubernetes, next to the api image in the same
# registry (images.yml publishes it), unless images.test_samba says.
SAMBA_IMAGE_NAME = "swarmforge-studio-test-samba"


def samba_users_spec() -> str:
    """SAMBA_USERS for the Samba image: "login:first:last:group ..."."""
    return " ".join(f"{login}:{first}:{last}:{group}" for login, first, last, group in SAMBA_USERS)


def registry_samba_image(answers: dict) -> str:
    """images.test_samba, or the api image's name with the Samba image's
    name in its place (same registry, same tag)."""
    images = answers.get("images") or {}
    if images.get("test_samba"):
        return str(images["test_samba"])
    api = str(images.get("api") or "")
    repo, sep, tag = api.rpartition(":")
    if not sep or "/" in tag:
        repo, tag = api, "latest"
    head, _, _ = repo.rpartition("/")
    return f"{head + '/' if head else ''}{SAMBA_IMAGE_NAME}:{tag}"


def keycloak_gateway_service(answers: dict, namespace: str) -> dict:
    """The Service Zitadel reaches Keycloak through (see above): port 443,
    and also the public HTTPS port when it isn't 443, both to Keycloak's
    own HTTPS port."""
    ports = [{"name": "https", "port": 443, "targetPort": KEYCLOAK_HTTPS_PORT}]
    public = config.public_https_port(answers)
    if public != 443:
        ports.append({"name": "https-public", "port": public, "targetPort": KEYCLOAK_HTTPS_PORT})
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {
            "name": KEYCLOAK_GATEWAY_SERVICE,
            "namespace": namespace,
            "labels": {"app.kubernetes.io/part-of": "swarmforge"},
        },
        "spec": {
            "type": "ClusterIP",
            "selector": {
                "app.kubernetes.io/name": "keycloak",
                "app.kubernetes.io/part-of": "swarmforge",
            },
            "ports": ports,
        },
    }


def ca_configmap(namespace: str, ca_pem: str) -> dict:
    """The CA Zitadel trusts for Keycloak's certificate (on top of its
    usual roots)."""
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": CA_CONFIGMAP,
            "namespace": namespace,
            "labels": {"app.kubernetes.io/part-of": "swarmforge"},
        },
        "data": {"ca.crt": ca_pem},
    }


def helm_values(answers: dict, *, keycloak_ip: str | None, samba_image: str, ca: bool) -> dict:
    """The chart's `testIdp` section (no secrets: those are in the one
    Secret, kubernetes_secret_data below)."""
    return {
        "enabled": True,
        "keycloakIP": keycloak_ip or "",
        "keycloakURL": config.keycloak_url(answers),
        "caConfigMap": CA_CONFIGMAP if ca else "",
        "samba": {
            "image": samba_image,
            "realm": samba_realm(answers),
            "domain": SAMBA_NETBIOS,
            "users": samba_users_spec(),
            "logins": [login for login, *_ in SAMBA_USERS],
        },
    }


def kubernetes_secret_data(answers: dict, secrets: dict) -> dict[str, str]:
    """The test IdPs' keys in the chart's Secret: the passwords, and the
    realm Keycloak imports on its first start (it holds passwords too)."""
    data = {
        "test-idp-samba-admin-password": secrets[SAMBA_ADMIN_KEY],
        "test-idp-keycloak-admin-password": secrets[KEYCLOAK_ADMIN_KEY],
        "test-idp-keycloak-realm": realm_json(answers, secrets),
    }
    for login, *_ in SAMBA_USERS:
        data[f"test-idp-password-{login}"] = secrets[user_password_key(login)]
    return data


def keycloak_realm(answers: dict, secrets: dict) -> dict:
    """The test realm Keycloak imports on its first start: its users and
    a confidential client for Zitadel (redirects only to the sign-in
    service)."""
    domain = base_domain(answers)
    users = [
        {
            "username": login,
            "enabled": True,
            "email": f"{login}@{KEYCLOAK_REALM}.{domain}",
            "emailVerified": True,
            "firstName": first,
            "lastName": last,
            "credentials": [
                {
                    "type": "password",
                    "value": secrets[user_password_key(login)],
                    "temporary": False,
                }
            ],
        }
        for login, first, last in KEYCLOAK_USERS
    ]
    return {
        "realm": KEYCLOAK_REALM,
        "displayName": "Acme (SwarmForge test identity provider)",
        "enabled": True,
        "sslRequired": "external",
        "registrationAllowed": False,
        "users": users,
        "clients": [
            {
                "clientId": KEYCLOAK_CLIENT_ID,
                "name": "SwarmForge sign-in (Zitadel)",
                "enabled": True,
                "protocol": "openid-connect",
                "publicClient": False,
                "clientAuthenticatorType": "client-secret",
                "secret": secrets[KEYCLOAK_CLIENT_SECRET_KEY],
                "standardFlowEnabled": True,
                "directAccessGrantsEnabled": False,
                "implicitFlowEnabled": False,
                "serviceAccountsEnabled": False,
                "redirectUris": [f"{config.auth_url(answers)}/*"],
                "webOrigins": [config.auth_url(answers)],
                "attributes": {"post.logout.redirect.uris": f"{config.auth_url(answers)}/*"},
            }
        ],
    }


def realm_json(answers: dict, secrets: dict) -> str:
    return json.dumps(keycloak_realm(answers, secrets), indent=2, sort_keys=True) + "\n"


def summary_lines(answers: dict) -> list[str]:
    """For the installer's summary: where the test IdPs are and who signs
    in, never a password."""
    users = ", ".join(u[0] for u in SAMBA_USERS if u[0] != SAMBA_BIND_USER)
    kc_users = ", ".join(u[0] for u in KEYCLOAK_USERS)
    return [
        "These are test stand-ins, not for production.",
        f"Samba AD:  realm {samba_realm(answers)} (base DN {samba_base_dn(answers)}), "
        "LDAP at ldap://samba:389 on the stack's private network only",
        f"           users {users}; '{SAMBA_BIND_USER}' to search the directory with; "
        "administrator 'Administrator'",
        f"Keycloak:  {keycloak_issuer(answers)}   (realm '{KEYCLOAK_REALM}', users {kc_users}; "
        f"client '{KEYCLOAK_CLIENT_ID}' for Zitadel)",
        f"           admin console {config.keycloak_url(answers)}/admin/ (user 'admin')",
        "Passwords: test_idp_* in secrets.json (docs/deployment/test-idp.md)",
    ]
