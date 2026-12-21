"""The installer's one settings source: the answers file.

Everything the installer deploys (the compose env file, the Helm values,
the Kubernetes Secret, the TLS and DNS files) is rendered from one
answers dictionary plus the generated secrets — the same answers give the
same result on every target. Secrets never live in the answers file; they
are kept in `secrets.json` (mode 0600) next to it in the work directory.

An answers file is JSON (see docs/deployment/answers.example.json). Any
key left out takes the default below, or is asked for interactively.
"""

from __future__ import annotations

import copy
import ipaddress
import json
import re
from pathlib import Path
from typing import Any

TARGETS = ("compose", "swarm", "k3s", "kubernetes")
DNS_MODES = ("existing", "internal")
TLS_MODES = ("existing", "letsencrypt", "internal")
POSTGRES_MODES = ("bundled", "external")
IMAGE_SOURCES = ("build", "registry")
EMAIL_MODES = ("none", "gmail", "smtp")
SSLMODES = ("disable", "require", "verify-ca", "verify-full")
# On k3s/Kubernetes the system's DNS server is a ClusterIP Service on port
# 53, and, only if you ask (dns.lan), also on this port for computers on
# your network. Never 53 there: k3s's ServiceLB (the CNI's portmap behind
# any hostPort) opens a LoadBalancer port on every address of the node,
# 127.0.0.53 included, so the host's own resolver (systemd-resolved) would
# get the SwarmForge zone's server and the host would lose name
# resolution. Not 5353 either: that's mDNS (Avahi) on many Linux hosts.
K8S_DNS_LAN_PORT = 5354

# An email domain, as in the answers' sign-up lists.
_DOMAIN = re.compile(r"(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")

DEFAULTS: dict[str, Any] = {
    "target": None,  # compose | swarm | k3s | kubernetes (detected and asked)
    "host_ip": None,  # this host's address the hostnames point at (detected)
    "dns": {
        "mode": None,  # existing | internal
        "domain": None,  # base domain, e.g. example.com or swarmforge.internal
        "api_host": None,  # default api.<domain>
        "auth_host": None,  # default auth.<domain>
        "bind_ip": None,  # internal DNS: address the DNS server listens on
        # Internal DNS port for computers on your network. Empty: 53 on
        # Docker, K8S_DNS_LAN_PORT on k3s/Kubernetes (never 53 there).
        "port": None,
        # k3s/Kubernetes only: also answer computers on your network at the
        # node's address on `port`. Off: only on the cluster IP.
        "lan": False,
    },
    "tls": {
        "mode": None,  # existing | letsencrypt | internal
        "cert_file": None,
        "key_file": None,
        "email": None,  # Let's Encrypt expiry notices
        # existing: the CA that signed your certificate, if it isn't one the
        # system already trusts (used only by the installer's health check).
        "ca_file": None,
    },
    "postgres": {
        "mode": None,  # bundled | external
        "host": None,
        "port": 5432,
        "user": "postgres",
        "sslmode": "disable",
        # The password is never kept here: interactively it's asked for,
        # non-interactively it comes from SWARMFORGE_DB_PASSWORD.
    },
    "ports": {"http": 80, "https": 443},
    "images": {
        "source": "build",  # build here from this checkout, or pull from a registry
        "api": None,
        "worker": None,
        "push_registry": None,  # Kubernetes without a local image import
    },
    "kubernetes": {
        "context": None,
        "namespace": "swarmforge",
        "ingress_class": None,
        "storage_class": None,
        "install_cert_manager": False,
    },
    "admin": {
        # Leave empty to use deploy/seed_admin_org.py's own defaults.
        "email": None,
        "username": None,
    },
    "observability": {
        # Prometheus (metrics), Loki (logs), Tempo (traces) and Grafana to
        # show them, deployed with the stack. Grafana is reached at
        # grafana_host (default grafana.<domain>) through the same proxy.
        "enabled": True,
        "grafana_host": None,
        "retention_days": 14,
    },
    "system_tools": {
        # One sign-in for the deployment's own tools: Grafana and the
        # Temporal UI use the stack's Zitadel login, and only system
        # administrators (role system_admin, docs/deployment/sso.md) get
        # in. Needs the seed (the platform org it creates).
        "single_sign_on": True,
        # Temporal's web UI (workflows and their history), at
        # temporal_host (default temporal.<domain>), behind that sign-in.
        "temporal_ui": True,
        "temporal_host": None,
    },
    "email": {
        # The mail server Zitadel sends through: member invitations,
        # password resets. none: no email; invitations come back as a
        # link for the admin to pass on. See docs/deployment/email.md.
        "mode": "none",  # none | gmail | smtp
        "address": None,  # gmail: the Gmail address (login and sender)
        "host": None,  # smtp: host:port
        "user": None,  # smtp: login (empty: none)
        "sender": None,  # smtp: the From address
        "sender_name": "SwarmForge Studio",
        "reply_to": None,
        "test_to": None,  # send a test email here before turning it on
        # The password is never kept here: interactively it's asked for,
        # non-interactively it comes from SWARMFORGE_SMTP_PASSWORD.
    },
    "test_idp": {
        # Test stand-ins for an organization's own identity provider: a
        # Samba Active Directory domain controller (LDAP) and a Keycloak
        # server (OIDC), run as services of the stack itself, with no host
        # packages or host ports. For trying org sign-in, never for
        # production. Compose only for now. See docs/deployment/test-idp.md.
        "enabled": False,
        "keycloak_host": None,  # default keycloak.<domain>
        # A small Docker network of its own between Zitadel and the proxy,
        # so Zitadel can reach the test Keycloak while every other private
        # address stays closed to it (org_sign_in below).
        "network": "172.31.250.0/28",
    },
    "signup": {
        # People create their own account from the sign-in page: alone
        # ("individual") or with a new organization they're the first
        # admin of ("org"). Off unless turned on. Needs email (Zitadel
        # must send the invitation) and the terms and privacy notice they
        # accept. No payment. See docs/deployment/signup.md.
        "enabled": False,
        "kinds": ["individual", "org"],
        "terms_url": None,
        "privacy_url": None,
        "terms_version": "1",
        # Bot protection (app/api/signup_guard.py): only these email
        # domains may sign up (empty: any), these may not (on top of the
        # built-in throwaway-mail list), and at most this many sign-ups
        # an hour for the whole server.
        "allowed_domains": [],
        "blocked_domains": [],
        "max_per_hour": 50,
    },
    "org_sign_in": {
        # Zitadel won't call private addresses (10.x, 172.16-31.x,
        # 192.168.x and the like) on behalf of an organization's sign-in
        # provider, so an org admin can't point it at the system's own
        # services. A provider inside your network (Keycloak, ADFS) is
        # reached only at the addresses listed here, e.g. "10.20.0.15/32".
        # Providers on the internet (Entra ID, Okta, Google) need nothing.
        # LDAP isn't affected. See docs/deployment/org-sign-in.md.
        "internal_networks": [],
    },
    "seed": True,  # run the one-time Zitadel seed (org, project, roles, admin)
    # Consent for changes to this host outside the SwarmForge stack itself
    # (installing Docker, k3s or Helm). Interactive runs ask each time.
    "allow_host_changes": False,
}

_HOSTNAME = re.compile(
    r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def deep_merge(base: dict, override: dict) -> dict:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def load_answers(path: Path | None) -> dict:
    """Defaults, overlaid with the answers file if there is one."""
    answers = copy.deepcopy(DEFAULTS)
    if path is not None:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"{path}: the answers file must hold a JSON object")
        unknown = set(data) - set(DEFAULTS) - {"$schema", "_comment"}
        if unknown:
            raise ValueError(f"{path}: unknown keys {sorted(unknown)}")
        data = {k: v for k, v in data.items() if not k.startswith(("$", "_"))}
        answers = deep_merge(answers, data)
    return answers


def save_answers(answers: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(answers, indent=2, sort_keys=True) + "\n", encoding="utf-8")


# -- validators: return an error message, or None ----------------------
def valid_hostname(value: str) -> str | None:
    if not _HOSTNAME.match(value.lower()):
        return f"'{value}' isn't a valid host name (letters, digits, dots and dashes)"
    return None


def valid_email(value: str) -> str | None:
    return None if _EMAIL.match(value) else f"'{value}' isn't an email address"


def valid_ip(value: str) -> str | None:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return f"'{value}' isn't an IP address"
    return None


def valid_port(value: str | int) -> str | None:
    try:
        port = int(value)
    except (TypeError, ValueError):
        return f"'{value}' isn't a port number"
    return None if 1 <= port <= 65535 else f"{port} is outside 1-65535"


def valid_file(value: str) -> str | None:
    return None if Path(value).expanduser().is_file() else f"no file at {value}"


def validate(answers: dict) -> list[str]:
    """Problems with a complete set of answers (after the questions)."""
    errors: list[str] = []

    def need(cond: bool, message: str) -> None:
        if not cond:
            errors.append(message)

    need(answers.get("target") in TARGETS, f"target must be one of {', '.join(TARGETS)}")
    dns, tls, pg = answers["dns"], answers["tls"], answers["postgres"]
    need(dns.get("mode") in DNS_MODES, f"dns.mode must be one of {', '.join(DNS_MODES)}")
    need(tls.get("mode") in TLS_MODES, f"tls.mode must be one of {', '.join(TLS_MODES)}")
    need(
        pg.get("mode") in POSTGRES_MODES,
        f"postgres.mode must be one of {', '.join(POSTGRES_MODES)}",
    )
    email = answers.get("email") or {}
    need(
        email.get("mode", "none") in EMAIL_MODES,
        f"email.mode must be one of {', '.join(EMAIL_MODES)}",
    )
    if email.get("mode") == "gmail":
        need(
            bool(email.get("address")) and valid_email(email["address"]) is None,
            "email.address must be the Gmail address to send from",
        )
    if email.get("mode") == "smtp":
        need(
            bool(email.get("host")) and ":" in str(email["host"]),
            "email.host must be host:port",
        )
        need(
            bool(email.get("sender")) and valid_email(email["sender"]) is None,
            "email.sender must be an email address",
        )
    if email.get("test_to"):
        need(valid_email(email["test_to"]) is None, "email.test_to must be an email address")
    for name in ("api_host", "auth_host"):
        host = dns.get(name)
        need(bool(host) and valid_hostname(host) is None, f"dns.{name} must be a host name")
    if dns.get("api_host") and dns.get("api_host") == dns.get("auth_host"):
        errors.append("dns.api_host and dns.auth_host must be different names")
    host_ip = answers.get("host_ip")
    need(bool(host_ip) and valid_ip(str(host_ip)) is None, "host_ip must be an IP address")
    if dns.get("mode") == "internal":
        need(
            bool(dns.get("domain")) and valid_hostname(dns["domain"]) is None,
            "dns.domain (the internal zone) must be a domain name",
        )
        port_ok = dns.get("port") in (None, "") or valid_port(dns["port"]) is None
        need(port_ok, "dns.port must be a port number")
        if port_ok and dns_on_lan(answers) and is_kubernetes(answers) and dns_port(answers) == 53:
            errors.append(
                "dns.port can't be 53 on k3s/Kubernetes: the cluster would open it on every "
                "address of the node, 127.0.0.53 included, and the host would lose its own DNS. "
                f"Use another port (for example {K8S_DNS_LAN_PORT}), or set dns.lan to false"
            )
        if answers.get("target") in ("compose",):
            need(
                bool(dns.get("bind_ip")) and valid_ip(str(dns["bind_ip"])) is None,
                "dns.bind_ip must be an IP address",
            )
    if tls.get("mode") == "existing":
        for name in ("cert_file", "key_file"):
            need(
                bool(tls.get(name)) and valid_file(tls[name]) is None, f"tls.{name}: file not found"
            )
    if tls.get("mode") == "letsencrypt":
        need(
            bool(tls.get("email")) and valid_email(tls["email"]) is None,
            "tls.email must be an email address for Let's Encrypt",
        )
        need(
            dns.get("mode") == "existing",
            "Let's Encrypt needs a public domain you own (dns.mode existing)",
        )
        if answers.get("target") in ("compose", "swarm"):
            need(
                int(answers["ports"]["http"]) == 80 and int(answers["ports"]["https"]) == 443,
                "Let's Encrypt needs ports 80 and 443",
            )
    if pg.get("mode") == "external":
        need(bool(pg.get("host")), "postgres.host is required for an external Postgres")
        need(valid_port(pg.get("port")) is None, "postgres.port must be a port number")
        need(bool(pg.get("user")), "postgres.user is required")
        need(
            pg.get("sslmode") in SSLMODES, f"postgres.sslmode must be one of {', '.join(SSLMODES)}"
        )
    for name in ("http", "https"):
        need(valid_port(answers["ports"].get(name)) is None, f"ports.{name} must be a port number")
    images = answers["images"]
    need(
        images.get("source") in IMAGE_SOURCES,
        f"images.source must be one of {', '.join(IMAGE_SOURCES)}",
    )
    if images.get("source") == "registry":
        need(
            bool(images.get("api")) and bool(images.get("worker")),
            "images.api and images.worker are required when images.source is registry",
        )
    obs = answers.get("observability") or {}
    if obs.get("enabled"):
        host = grafana_host(answers)
        need(
            bool(host) and valid_hostname(host) is None,
            "observability.grafana_host must be a host name",
        )
        if host and host in (dns.get("api_host"), dns.get("auth_host")):
            errors.append("observability.grafana_host must differ from the API and auth names")
        days = obs.get("retention_days")
        need(
            isinstance(days, int) and 1 <= days <= 3650,
            "observability.retention_days must be a whole number of days (1-3650)",
        )
    tools = answers.get("system_tools") or {}
    if temporal_ui_enabled(answers):
        host = temporal_host(answers)
        need(
            bool(host) and valid_hostname(host) is None,
            "system_tools.temporal_host must be a host name",
        )
        others = (dns.get("api_host"), dns.get("auth_host"), grafana_host(answers))
        if host and host in others:
            errors.append("system_tools.temporal_host must differ from the other host names")
    if tools.get("temporal_ui") and not tools.get("single_sign_on", True):
        errors.append(
            "system_tools.temporal_ui needs system_tools.single_sign_on: the Temporal UI has "
            "no sign-in of its own"
        )
    if single_sign_on(answers) and not answers.get("seed", True):
        errors.append(
            "system_tools.single_sign_on needs the seed (it signs in the platform org's "
            "system admins); turn it off or keep seed on"
        )
    if test_idp_enabled(answers):
        need(
            answers.get("target") in TEST_IDP_TARGETS,
            "test_idp runs on the compose, k3s and kubernetes targets (not swarm)",
        )
        host = keycloak_host(answers)
        need(
            bool(host) and valid_hostname(host) is None,
            "test_idp.keycloak_host must be a host name",
        )
        others = (
            dns.get("api_host"),
            dns.get("auth_host"),
            grafana_host(answers) if observability_enabled(answers) else None,
            temporal_host(answers) if temporal_ui_enabled(answers) else None,
        )
        if host and host in others:
            errors.append("test_idp.keycloak_host must differ from the other host names")
        if answers.get("target") == "compose":
            # Docker's own network between Zitadel and the proxy; on
            # Kubernetes Zitadel reaches Keycloak's own Service instead.
            net_error = _openable_network(test_idp_network(answers), max_prefix=29)
            if net_error:
                errors.append(f"test_idp.network: {net_error}")
        samba_image = (answers.get("images") or {}).get("test_samba")
        if samba_image is not None:
            need(
                isinstance(samba_image, str) and bool(samba_image.strip()),
                "images.test_samba must be an image name",
            )
    if signup_enabled(answers):
        signup = answers.get("signup") or {}
        kinds = signup.get("kinds") or []
        need(
            isinstance(kinds, list) and bool(kinds) and set(kinds) <= {"individual", "org"},
            'signup.kinds must list "individual", "org" or both',
        )
        for key in ("terms_url", "privacy_url"):
            need(
                isinstance(signup.get(key), str)
                and bool(re.fullmatch(r"https://[^\s]+", signup.get(key) or "")),
                f"signup.{key} must be an https:// address when sign-up is on",
            )
        version = str(signup.get("terms_version") or "")
        need(
            bool(re.fullmatch(r"[A-Za-z0-9._-]{1,40}", version)),
            "signup.terms_version must be a short version label, like 1 or 2026-12",
        )
        for key in ("allowed_domains", "blocked_domains"):
            domains = signup.get(key) or []
            need(
                isinstance(domains, list)
                and all(isinstance(d, str) and _DOMAIN.fullmatch(d.lower()) for d in domains),
                f"signup.{key} must be a list of email domains, like example.com",
            )
        per_hour = signup.get("max_per_hour", 50)
        need(
            isinstance(per_hour, int) and not isinstance(per_hour, bool) and per_hour >= 0,
            "signup.max_per_hour must be a whole number (0: no hourly cap)",
        )
    nets = (answers.get("org_sign_in") or {}).get("internal_networks") or []
    if not isinstance(nets, list):
        errors.append("org_sign_in.internal_networks must be a list of addresses")
    else:
        for net in nets:
            net_error = _openable_network(net)
            if net_error:
                errors.append(f"org_sign_in.internal_networks: {net_error}")
    admin_email = answers["admin"].get("email")
    if admin_email:
        need(valid_email(admin_email) is None, "admin.email must be an email address")
    return errors


# -- derived values ----------------------------------------------------
def https_suffix(answers: dict) -> str:
    port = int(answers["ports"]["https"])
    return "" if port == 443 else f":{port}"


def public_https_port(answers: dict) -> int:
    return int(answers["ports"]["https"])


def auth_url(answers: dict) -> str:
    return f"https://{answers['dns']['auth_host']}{https_suffix(answers)}"


def api_url(answers: dict) -> str:
    return f"https://{answers['dns']['api_host']}{https_suffix(answers)}"


def observability_enabled(answers: dict) -> bool:
    return bool((answers.get("observability") or {}).get("enabled"))


def _sibling_host(answers: dict, label: str) -> str | None:
    """<label>.<domain>: the internal zone, or else the API name without
    its first label."""
    dns = answers.get("dns") or {}
    domain = dns.get("domain") if dns.get("mode") == "internal" else None
    if not domain and dns.get("api_host") and "." in dns["api_host"]:
        domain = dns["api_host"].split(".", 1)[1]
    return f"{label}.{domain.lower().rstrip('.')}" if domain else None


def grafana_host(answers: dict) -> str | None:
    """observability.grafana_host, or grafana.<domain>."""
    obs = answers.get("observability") or {}
    if obs.get("grafana_host"):
        return str(obs["grafana_host"]).lower().rstrip(".")
    return _sibling_host(answers, "grafana")


def single_sign_on(answers: dict) -> bool:
    """Grafana and the Temporal UI sign in through Zitadel
    (system_tools.single_sign_on, on by default)."""
    return bool((answers.get("system_tools") or {}).get("single_sign_on", True))


def temporal_ui_enabled(answers: dict) -> bool:
    tools = answers.get("system_tools") or {}
    return bool(tools.get("temporal_ui", True)) and single_sign_on(answers)


def temporal_host(answers: dict) -> str | None:
    """system_tools.temporal_host, or temporal.<domain>."""
    tools = answers.get("system_tools") or {}
    if tools.get("temporal_host"):
        return str(tools["temporal_host"]).lower().rstrip(".")
    return _sibling_host(answers, "temporal")


def temporal_ui_url(answers: dict) -> str:
    return f"https://{temporal_host(answers)}{https_suffix(answers)}"


def auth_netloc(answers: dict) -> str:
    """The sign-in service's public host[:port], which Zitadel goes by to
    pick the instance and to write the issuer into tokens."""
    return f"{answers['dns']['auth_host']}{https_suffix(answers)}"


def grafana_url(answers: dict) -> str:
    return f"https://{grafana_host(answers)}{https_suffix(answers)}"


def signup_enabled(answers: dict) -> bool:
    """People may create their own account (app/api/signup.py)."""
    return bool((answers.get("signup") or {}).get("enabled"))


def signup_kinds(answers: dict) -> list[str]:
    if not signup_enabled(answers):
        return []
    kinds = (answers.get("signup") or {}).get("kinds") or []
    return [k for k in ("individual", "org") if k in kinds]


# The targets the test identity providers run on: compose (Docker's own
# network to the proxy) and Kubernetes (the chart's test-idp.yaml).
TEST_IDP_TARGETS = ("compose", "k3s", "kubernetes")


def test_idp_enabled(answers: dict) -> bool:
    """The test identity providers (Samba AD and Keycloak) are deployed."""
    return bool((answers.get("test_idp") or {}).get("enabled"))


def keycloak_host(answers: dict) -> str | None:
    """test_idp.keycloak_host, or keycloak.<domain>."""
    test_idp = answers.get("test_idp") or {}
    if test_idp.get("keycloak_host"):
        return str(test_idp["keycloak_host"]).lower().rstrip(".")
    return _sibling_host(answers, "keycloak")


def keycloak_url(answers: dict) -> str:
    return f"https://{keycloak_host(answers)}{https_suffix(answers)}"


# -- what Zitadel may call -----------------------------------------------
# Zitadel's own default HTTPClient.DenyList (v4.22, cmd/defaults.yaml):
# the addresses it never calls for an identity provider, action or
# webhook. We hand Zitadel this same list minus the internal networks
# you allow (org_sign_in.internal_networks, and the test Keycloak's own
# network), so it can't reach the system's own services.
ZITADEL_DENYLIST: tuple[str, ...] = (
    "localhost",
    "0.0.0.0/8",
    "10.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "198.18.0.0/15",
    "::/128",
    "::1/128",
    "fc00::/7",
    "fe80::/10",
)
# The ranges a part of which may be opened: private networks, never
# loopback, link-local (cloud metadata) or unspecified addresses.
OPENABLE_RANGES = tuple(
    ipaddress.ip_network(net)
    for net in (
        "10.0.0.0/8",
        "100.64.0.0/10",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "fc00::/7",
    )
)
# The widest network that may be opened: a provider's own addresses, not
# a whole private range (which would hold the system's own services too).
OPEN_MIN_PREFIX = {4: 16, 6: 48}


def _openable_network(value: object, max_prefix: int | None = None) -> str | None:
    """Why `value` can't be opened to Zitadel, or None."""
    try:
        net = ipaddress.ip_network(str(value), strict=True)
    except ValueError:
        return f"{value!r} isn't an address or network like 10.20.0.15/32"
    if not any(net.version == r.version and net.subnet_of(r) for r in OPENABLE_RANGES):  # type: ignore[arg-type]
        return (
            f"{net} isn't inside a private range (10.0.0.0/8, 172.16.0.0/12, "
            "192.168.0.0/16, 100.64.0.0/10, 198.18.0.0/15, fc00::/7); addresses on the "
            "internet need no entry"
        )
    if net.prefixlen < OPEN_MIN_PREFIX[net.version]:
        return (
            f"{net} is too wide: list the provider's own addresses "
            f"(/{OPEN_MIN_PREFIX[net.version]} or narrower)"
        )
    if max_prefix is not None and net.prefixlen > max_prefix:
        return f"{net} is too small for a Docker network (/{max_prefix} or wider)"
    return None


def test_idp_network(answers: dict) -> str:
    return str((answers.get("test_idp") or {}).get("network") or "172.31.250.0/28")


def zitadel_allowed_networks(answers: dict, keycloak_ip: str | None = None) -> list[str]:
    """The internal networks Zitadel may call for an org's sign-in. On
    Kubernetes the test Keycloak is reached at its own Service's address
    (keycloak_ip, known once that Service exists), and only that one."""
    nets = [str(n) for n in (answers.get("org_sign_in") or {}).get("internal_networks") or []]
    if test_idp_enabled(answers):
        if is_kubernetes(answers):
            if keycloak_ip:
                nets.append(str(ipaddress.ip_network(keycloak_ip)))
        else:
            nets.append(test_idp_network(answers))
    return nets


def zitadel_denylist(answers: dict, keycloak_ip: str | None = None) -> list[str]:
    """Zitadel's default deny list without the allowed networks."""
    allowed = [ipaddress.ip_network(n) for n in zitadel_allowed_networks(answers, keycloak_ip)]
    out: list[str] = []
    for entry in ZITADEL_DENYLIST:
        if "/" not in entry:
            out.append(entry)
            continue
        parts = [ipaddress.ip_network(entry)]
        for hole in allowed:
            next_parts = []
            for part in parts:
                if part.version != hole.version or not part.overlaps(hole):
                    next_parts.append(part)
                elif part.subnet_of(hole):  # type: ignore[arg-type]
                    continue
                else:
                    next_parts.extend(part.address_exclude(hole))  # type: ignore[arg-type]
            parts = next_parts
        out.extend(str(p) for p in sorted(parts))  # type: ignore[type-var]
    return out


def public_hosts(answers: dict) -> list[str]:
    """Every name the proxy or ingress answers for (and the certificate
    must cover)."""
    hosts = [answers["dns"]["api_host"], answers["dns"]["auth_host"]]
    if observability_enabled(answers) and grafana_host(answers):
        hosts.append(grafana_host(answers))
    if temporal_ui_enabled(answers) and temporal_host(answers):
        hosts.append(temporal_host(answers))
    if test_idp_enabled(answers) and keycloak_host(answers):
        hosts.append(keycloak_host(answers))
    return hosts


def is_kubernetes(answers: dict) -> bool:
    return answers.get("target") in ("k3s", "kubernetes")


def dns_port(answers: dict) -> int:
    """The internal DNS server's port for computers on the network."""
    port = (answers.get("dns") or {}).get("port")
    if port in (None, ""):
        return K8S_DNS_LAN_PORT if is_kubernetes(answers) else 53
    return int(port)


def dns_on_lan(answers: dict) -> bool:
    """Whether computers on the network can ask the internal DNS server:
    always on Docker (it listens on dns.bind_ip), only with dns.lan on
    k3s/Kubernetes (otherwise it's on the cluster IP alone)."""
    dns = answers.get("dns") or {}
    return dns.get("mode") == "internal" and (
        not is_kubernetes(answers) or bool(dns.get("lan"))
    )
