"""Turns the answers and secrets into what each target reads: the compose
env file, the Helm values, the Kubernetes Secret, and the DNS zone. Pure
functions — no commands, no network — so they're easy to test."""

from __future__ import annotations

import json
import time
from pathlib import Path
from urllib.parse import quote

from installer import adminapi, config, mailserver, members, sso, testidp

INTERNAL_CERT = "/certs/tls.crt /certs/tls.key"


def db_host(answers: dict) -> str:
    pg = answers["postgres"]
    return "postgres" if pg["mode"] == "bundled" else pg["host"]


def db_user(answers: dict) -> str:
    return answers["postgres"].get("user") or "postgres"


def db_sslmode(answers: dict) -> str:
    return "disable" if answers["postgres"]["mode"] == "bundled" else answers["postgres"]["sslmode"]


def asyncpg_query(sslmode: str) -> str:
    # asyncpg takes `ssl=` rather than libpq's `sslmode=`.
    return "" if sslmode == "disable" else f"?ssl={sslmode}"


def database_url(answers: dict, secrets: dict) -> str:
    user = quote(db_user(answers), safe="")
    password = quote(secrets["db_password"], safe="")
    port = answers["postgres"]["port"] if answers["postgres"]["mode"] == "external" else 5432
    return (
        f"postgresql+asyncpg://{user}:{password}@{db_host(answers)}:{port}/swarmforge"
        f"{asyncpg_query(db_sslmode(answers))}"
    )


def zitadel_dsn(answers: dict, secrets: dict) -> str:
    user = quote(db_user(answers), safe="")
    password = quote(secrets["db_password"], safe="")
    port = answers["postgres"]["port"] if answers["postgres"]["mode"] == "external" else 5432
    return f"postgresql://{user}:{password}@{db_host(answers)}:{port}/zitadel?sslmode={db_sslmode(answers)}"


def caddy_tls(answers: dict) -> str:
    if answers["tls"]["mode"] == "letsencrypt":
        return answers["tls"]["email"]
    return INTERNAL_CERT


def signup_env(answers: dict, state: dict) -> dict[str, str]:
    """The API's sign-up settings (app/api/signup.py)."""
    signup = answers.get("signup") or {}
    on = config.signup_enabled(answers)
    return {
        "SWARMFORGE_SIGNUP_ENABLED": "true" if on else "false",
        "SWARMFORGE_SIGNUP_KINDS": ",".join(config.signup_kinds(answers)),
        "SWARMFORGE_SIGNUP_INDIVIDUALS_ORG_ID": (
            (state.get("signup") or {}).get("individuals_org_id", "") if on else ""
        ),
        "SWARMFORGE_TERMS_URL": (signup.get("terms_url") or "") if on else "",
        "SWARMFORGE_PRIVACY_URL": (signup.get("privacy_url") or "") if on else "",
        "SWARMFORGE_TERMS_VERSION": str(signup.get("terms_version") or "1"),
        "SWARMFORGE_SIGNUP_ALLOWED_DOMAINS": ",".join(signup.get("allowed_domains") or []),
        "SWARMFORGE_SIGNUP_BLOCKED_DOMAINS": ",".join(signup.get("blocked_domains") or []),
        "SWARMFORGE_SIGNUP_MAX_PER_HOUR": str(signup.get("max_per_hour", 50)),
    }


def signup_values(answers: dict, state: dict) -> dict[str, str | bool | int]:
    env = signup_env(answers, state)
    return {
        "enabled": env["SWARMFORGE_SIGNUP_ENABLED"] == "true",
        "kinds": env["SWARMFORGE_SIGNUP_KINDS"],
        "individualsOrgId": env["SWARMFORGE_SIGNUP_INDIVIDUALS_ORG_ID"],
        "termsUrl": env["SWARMFORGE_TERMS_URL"],
        "privacyUrl": env["SWARMFORGE_PRIVACY_URL"],
        "termsVersion": env["SWARMFORGE_TERMS_VERSION"],
        "allowedDomains": env["SWARMFORGE_SIGNUP_ALLOWED_DOMAINS"],
        "blockedDomains": env["SWARMFORGE_SIGNUP_BLOCKED_DOMAINS"],
        "maxPerHour": int(env["SWARMFORGE_SIGNUP_MAX_PER_HOUR"]),
    }


def compose_env(
    answers: dict, secrets: dict, state: dict, workdir: Path, images: dict
) -> dict[str, str]:
    """Every variable deploy/compose/*.yml reads."""
    pg = answers["postgres"]
    sslmode = db_sslmode(answers)
    env = {
        "SWARMFORGE_WORKDIR": str(workdir),
        "SWARMFORGE_API_IMAGE": images["api"],
        "SWARMFORGE_WORKER_IMAGE": images["worker"],
        "SWARMFORGE_API_HOST": answers["dns"]["api_host"],
        "SWARMFORGE_AUTH_HOST": answers["dns"]["auth_host"],
        "SWARMFORGE_AUTH_URL": config.auth_url(answers),
        # The API's own address: Slack's and Confluence's redirect
        # addresses hang on it, and so does where the browser may come
        # back to after someone connects an account (app/integrations).
        "SWARMFORGE_PUBLIC_BASE_URL": config.api_url(answers),
        "SWARMFORGE_HTTP_PORT": str(answers["ports"]["http"]),
        "SWARMFORGE_HTTPS_PORT": str(answers["ports"]["https"]),
        "SWARMFORGE_CADDY_TLS": caddy_tls(answers),
        "SWARMFORGE_DB_HOST": db_host(answers),
        "SWARMFORGE_DB_PORT": str(pg["port"] if pg["mode"] == "external" else 5432),
        "SWARMFORGE_DB_USER": db_user(answers),
        "SWARMFORGE_DB_USER_URLENC": quote(db_user(answers), safe=""),
        "SWARMFORGE_DB_PASSWORD": secrets["db_password"],
        "SWARMFORGE_DB_PASSWORD_URLENC": quote(secrets["db_password"], safe=""),
        "SWARMFORGE_DB_SSLMODE": sslmode,
        "SWARMFORGE_DB_TLS": "false" if sslmode == "disable" else "true",
        "SWARMFORGE_DB_URL_QUERY": asyncpg_query(sslmode),
        "SWARMFORGE_ZITADEL_MASTERKEY": secrets["zitadel_masterkey"],
        "SWARMFORGE_ZITADEL_ADMIN_PASSWORD": secrets["zitadel_admin_password"],
        "SWARMFORGE_LOGIN_COOKIE_SECRET": secrets["login_cookie_secret"],
        "SWARMFORGE_SECRETS_KEYS": secrets["swarmforge_secrets_keys"],
        "SWARMFORGE_SEED_PAT_EXPIRES": state["seed_pat_expires"],
        "SWARMFORGE_UNLIMITED_ORG_ID": (state.get("seed") or {}).get("org_id", ""),
        # The org whose system_admin role holders run the deployment
        # (app/api/auth.py): the one the seed created.
        "SWARMFORGE_PLATFORM_ORG_ID": sso.platform_org_id(state),
        # The web interface's sign-in app (installer/sso.py).
        "SWARMFORGE_WEB_CLIENT_ID": sso.web_client_id(answers, state),
        "SWARMFORGE_MEMBER_INVITES": mailserver.member_invites(state),
        **signup_env(answers, state),
        # The system tools' Zitadel project: the admin API grants a new
        # system admin there too (installer/adminapi.py).
        "SWARMFORGE_SYSTEM_PROJECT_ID": adminapi.system_project_id(state),
        "SWARMFORGE_NETWORK_DRIVER": "overlay" if answers["target"] == "swarm" else "bridge",
        # What Zitadel never calls for an org's sign-in provider: its own
        # default list, minus the internal networks you allowed.
        "SWARMFORGE_ZITADEL_DENYLIST": ",".join(config.zitadel_denylist(answers)),
    }
    if config.observability_enabled(answers):
        env.update(
            {
                "SWARMFORGE_GRAFANA_HOST": config.grafana_host(answers) or "",
                "SWARMFORGE_GRAFANA_URL": config.grafana_url(answers),
                "SWARMFORGE_GRAFANA_ADMIN_PASSWORD": secrets["grafana_admin_password"],
                "SWARMFORGE_OBS_RETENTION": retention(answers),
            }
        )
        env.update(grafana_mail_env(answers, secrets))
    env.update(sso_env(answers, secrets, state))
    if config.test_idp_enabled(answers):
        env.update(testidp.compose_env(answers, secrets))
    if answers["dns"]["mode"] == "internal":
        env["SWARMFORGE_DNS_PORT"] = str(config.dns_port(answers))
        if answers["dns"].get("bind_ip"):
            env["SWARMFORGE_DNS_BIND_IP"] = answers["dns"]["bind_ip"]
    return env


def grafana_mail_env(answers: dict, secrets: dict) -> dict[str, str]:
    """Grafana's own mail server (installer/mailserver.py), so it can email
    alerts by itself. Left out when there's none, or when the password
    has a quote or a line break, which an env file can't hold."""
    smtp = mailserver.grafana_smtp(answers, secrets)
    if smtp is None or any("'" in v or "\n" in v for v in smtp.values()):
        return {"SWARMFORGE_GRAFANA_SMTP_ENABLED": "false"}
    return {
        "SWARMFORGE_GRAFANA_SMTP_ENABLED": "true",
        "SWARMFORGE_GRAFANA_SMTP_HOST": smtp["host"],
        "SWARMFORGE_GRAFANA_SMTP_USER": smtp["user"],
        "SWARMFORGE_GRAFANA_SMTP_PASSWORD": smtp["password"],
        "SWARMFORGE_GRAFANA_SMTP_FROM": smtp["from"],
        "SWARMFORGE_GRAFANA_SMTP_FROM_NAME": smtp["from_name"],
    }


def sso_env(answers: dict, secrets: dict, state: dict) -> dict[str, str]:
    """The tools' sign-in settings (installer/sso.py), for the tools whose
    applications are set up."""
    tools = sso.ready(answers, secrets, state)
    env: dict[str, str] = {}
    if tools:
        env["SWARMFORGE_AUTH_NETLOC"] = config.auth_netloc(answers)
    if "grafana" in tools:
        env["SWARMFORGE_GRAFANA_SSO_CLIENT_ID"] = tools["grafana"]["client_id"]
        env["SWARMFORGE_GRAFANA_SSO_CLIENT_SECRET"] = tools["grafana"]["client_secret"]
    if "temporal" in tools:
        env.update(
            {
                "SWARMFORGE_TEMPORAL_HOST": config.temporal_host(answers) or "",
                "SWARMFORGE_TEMPORAL_UI_URL": config.temporal_ui_url(answers),
                "SWARMFORGE_TEMPORAL_SSO_CLIENT_ID": tools["temporal"]["client_id"],
                "SWARMFORGE_TEMPORAL_SSO_CLIENT_SECRET": tools["temporal"]["client_secret"],
                "SWARMFORGE_TEMPORAL_COOKIE_SECRET": secrets[sso.COOKIE_SECRET_KEY],
            }
        )
    return env


def retention(answers: dict) -> str:
    """How long Prometheus, Loki and Tempo keep data, in hours ("336h")."""
    days = int((answers.get("observability") or {}).get("retention_days") or 14)
    return f"{days * 24}h"


# Where Prometheus finds the worker replicas and the Temporal server on
# each target's private network (deploy/helm/swarmforge/files/observability).
SCRAPE_NAMES = {
    "compose": {"__WORKER_DNS__": "worker", "__TEMPORAL_DNS__": "temporal"},
    "swarm": {"__WORKER_DNS__": "tasks.worker", "__TEMPORAL_DNS__": "tasks.temporal"},
}


def prometheus_config(template: str, target: str) -> str:
    for placeholder, name in SCRAPE_NAMES[target].items():
        template = template.replace(placeholder, name)
    return template


def env_file_text(env: dict[str, str]) -> str:
    """A compose env file. Values are single-quoted, which compose reads
    literally (no ${...} expansion)."""
    lines = ["# Written by the SwarmForge installer. Holds secrets: keep it private."]
    for key in sorted(env):
        value = env[key]
        if "'" in value or "\n" in value:
            raise ValueError(
                f"{key} contains a quote or a line break, which an env file can't hold"
            )
        lines.append(f"{key}='{value}'")
    return "\n".join(lines) + "\n"


def compose_files(
    answers: dict, repo: Path, secrets: dict | None = None, state: dict | None = None
) -> list[Path]:
    base = repo / "deploy" / "compose"
    files = [base / "docker-compose.prod.yml"]
    if answers["postgres"]["mode"] == "bundled":
        files.append(base / "docker-compose.postgres.yml")
    if config.observability_enabled(answers):
        files.append(base / "docker-compose.observability.yml")
    tools = sso.ready(answers, secrets or {}, state or {})
    if tools:
        files.append(base / "docker-compose.sso.yml")
    if "grafana" in tools:
        files.append(base / "docker-compose.sso-grafana.yml")
    if "temporal" in tools:
        files.append(base / "docker-compose.temporal-ui.yml")
    if config.test_idp_enabled(answers):
        files.append(base / "docker-compose.test-idp.yml")
    if answers["dns"]["mode"] == "internal":
        swarm = answers["target"] == "swarm"
        files.append(base / ("docker-compose.dns.swarm.yml" if swarm else "docker-compose.dns.yml"))
    return files


def zone_names(answers: dict) -> list[tuple[str, str]]:
    """(relative name, host) for every SwarmForge host inside the zone."""
    zone = answers["dns"]["domain"].lower().rstrip(".")
    names = []
    for host in config.public_hosts(answers):
        host = host.lower().rstrip(".")
        if host.endswith("." + zone):
            names.append((host[: -len(zone) - 1], host))
    return names


def zone_file(answers: dict, serial: int | None = None) -> str:
    zone = answers["dns"]["domain"].lower().rstrip(".")
    ip = answers["host_ip"]
    serial = serial or int(time.strftime("%Y%m%d01"))
    record = "AAAA" if ":" in ip else "A"
    lines = [
        f"$ORIGIN {zone}.",
        "$TTL 300",
        f"@ IN SOA ns.{zone}. hostmaster.{zone}. {serial} 3600 600 86400 300",
        f"@ IN NS ns.{zone}.",
        f"ns IN {record} {ip}",
    ]
    lines += [f"{name} IN {record} {ip}" for name, _ in zone_names(answers)]
    return "\n".join(lines) + "\n"


def zone_serial(text: str) -> int | None:
    """The SOA serial of a zone file written by zone_file(), or None."""
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 7 and parts[1:3] == ["IN", "SOA"] and parts[5].isdigit():
            return int(parts[5])
    return None


def next_zone_file(answers: dict, previous: str | None = None, today: str | None = None) -> str:
    """The zone file to write over `previous` (the one on disk, if any).

    CoreDNS reloads a zone only when its SOA serial goes up, so any change
    gets a larger serial (YYYYMMDDnn, then one more than the last one on a
    second change the same day); an unchanged zone keeps its serial, so a
    re-run that changes nothing changes nothing."""
    old = zone_serial(previous) if previous else None
    if old is not None and zone_file(answers, serial=old) == previous:
        return previous
    base = int((today or time.strftime("%Y%m%d")) + "01")
    serial = base if old is None else max(base, old + 1)
    return zone_file(answers, serial=serial)


def corefile(answers: dict) -> str:
    zone = answers["dns"]["domain"].lower().rstrip(".")
    return (
        "# The system's own DNS server: answers for this zone only, never\n"
        "# forwards or recurses.\n"
        f"{zone}:53 {{\n    file /etc/coredns/zone.db\n    errors\n}}\n"
    )


def helm_values(
    answers: dict,
    state: dict,
    images: dict,
    *,
    target_ip: str | None = None,
    secrets: dict | None = None,
    keycloak_ip: str | None = None,
    test_idp_ca: bool = False,
) -> dict:
    """The chart's values. keycloak_ip is the test Keycloak's own Service
    address (installer/testidp.py), the one internal address Zitadel may
    call besides org_sign_in's; test_idp_ca says the CA ConfigMap Zitadel
    trusts it with is there."""
    pg = answers["postgres"]
    kube = answers["kubernetes"]
    tls_mode = answers["tls"]["mode"]
    values: dict = {
        "images": {
            "api": images["api"],
            "worker": images["worker"],
            "pullPolicy": images.get("pullPolicy", "IfNotPresent"),
        },
        "secrets": {"existingSecret": "swarmforge-secrets"},
        "hosts": {
            "api": answers["dns"]["api_host"],
            "auth": answers["dns"]["auth_host"],
            "httpsPort": int(answers["ports"]["https"]),
        },
        "database": {
            "bundled": pg["mode"] == "bundled",
            "host": pg.get("host") or "",
            "port": int(pg["port"]) if pg["mode"] == "external" else 5432,
            "user": db_user(answers),
            "sslmode": db_sslmode(answers),
        },
        "ingress": {
            "enabled": True,
            "className": kube.get("ingress_class") or "",
            "tls": {
                "mode": "letsencrypt" if tls_mode == "letsencrypt" else "existing",
                "secretName": "swarmforge-tls",
                "letsencrypt": {"email": answers["tls"].get("email") or ""},
            },
        },
        "dns": {"enabled": False},
        "api": {
            "unlimitedOrgId": (state.get("seed") or {}).get("org_id", ""),
            "platformOrgId": sso.platform_org_id(state),
            "webClientId": sso.web_client_id(answers, state),
            "memberInvites": mailserver.member_invites(state),
            "signup": signup_values(answers, state),
        },
        "zitadel": {
            "seedPatExpires": state["seed_pat_expires"],
            "httpClientDenyList": config.zitadel_denylist(answers, keycloak_ip),
        },
        # The installer sets up member management itself (installer/members.py)
        # and puts the token in the Secret; its id (not secret) rolls the
        # api pods when it changes.
        "members": {"configure": False, "tokenRevision": members.token_revision(state)},
        # The same for the system admin API's two tokens (installer/adminapi.py).
        "adminApi": {
            "configure": False,
            "tokenRevision": adminapi.token_revision(state),
            "systemProjectId": adminapi.system_project_id(state),
        },
        "observability": {"enabled": config.observability_enabled(answers)},
    }
    if config.observability_enabled(answers):
        values["hosts"]["grafana"] = config.grafana_host(answers)
        values["observability"]["retention"] = retention(answers)
        # Grafana's own mail server (installer/mailserver.py); its password
        # is smtp-password in the Secret, never a Helm value.
        smtp = mailserver.grafana_smtp(answers, secrets or {})
        values["observability"]["grafana"] = {
            "mail": {
                "enabled": smtp is not None,
                "host": smtp["host"] if smtp else "",
                "user": smtp["user"] if smtp else "",
                "from": smtp["from"] if smtp else "",
                "fromName": smtp["from_name"] if smtp else "",
            }
        }
    values["sso"] = helm_sso(answers, secrets or {}, state)
    if values["sso"]["temporalUi"]:
        values["hosts"]["temporal"] = config.temporal_host(answers)
    if config.test_idp_enabled(answers):
        values["hosts"]["keycloak"] = config.keycloak_host(answers)
        values["testIdp"] = testidp.helm_values(
            answers,
            keycloak_ip=keycloak_ip,
            samba_image=images.get("samba") or testidp.registry_samba_image(answers),
            ca=test_idp_ca,
        )
    else:
        values["testIdp"] = {"enabled": False}
    if kube.get("storage_class"):
        values["database"]["storageClass"] = kube["storage_class"]
        values["zitadel"]["storageClass"] = kube["storage_class"]
        values["observability"]["storageClass"] = kube["storage_class"]
        if config.test_idp_enabled(answers):
            values["testIdp"]["storageClass"] = kube["storage_class"]
    if answers["dns"]["mode"] == "internal":
        values["dns"] = {
            "enabled": True,
            "zone": answers["dns"]["domain"],
            "targetIP": target_ip or answers["host_ip"],
            # Only on the cluster's own address: a LoadBalancer on k3s
            # (ServiceLB) takes port 53 on the node itself, which takes
            # over the host's own DNS lookups (systemd-resolved on
            # 127.0.0.53) and leaves the host unable to resolve names.
            "service": {"type": "ClusterIP", "port": 53},
            # Computers on the network, only if asked, and never on 53
            # (config.K8S_DNS_LAN_PORT says why).
            "lan": {"enabled": config.dns_on_lan(answers), "port": config.dns_port(answers)},
        }
    return values


def helm_sso(answers: dict, secrets: dict, state: dict) -> dict:
    """The chart's `sso` section: a tool is wired only once its Zitadel
    application exists (installer/sso.py), with its client id here and
    its secret in the Secret."""
    tools = sso.ready(answers, secrets, state)
    return {
        "enabled": bool(tools),
        "grafanaClientId": (tools.get("grafana") or {}).get("client_id", ""),
        "temporalClientId": (tools.get("temporal") or {}).get("client_id", ""),
        "temporalUi": "temporal" in tools,
    }


def kubernetes_secret(answers: dict, secrets: dict, namespace: str) -> dict:
    """The one Secret the chart reads (applied with kubectl, never put in
    the Helm values, so it isn't stored in Helm's release history)."""
    data = {
        "db-password": secrets["db_password"],
        "zitadel-masterkey": secrets["zitadel_masterkey"],
        "zitadel-admin-password": secrets["zitadel_admin_password"],
        "login-cookie-secret": secrets["login_cookie_secret"],
        "swarmforge-secrets-keys": secrets["swarmforge_secrets_keys"],
        "grafana-admin-password": secrets["grafana_admin_password"],
        "database-url": database_url(answers, secrets),
        "zitadel-database-dsn": zitadel_dsn(answers, secrets),
    }
    if secrets.get("smtp_password"):
        # For the chart's own email setup Job, when it's turned on
        # (email.configure); the installer itself passes it directly.
        data["smtp-password"] = secrets["smtp_password"]
    if secrets.get(members.SECRET_KEY):
        # The member-management service account's token, mounted into the
        # api pods as a file (installer/members.py).
        data["zitadel-members-token"] = secrets[members.SECRET_KEY]
    # The system admin API's Zitadel and Grafana tokens (installer/adminapi.py).
    if secrets.get(adminapi.ZITADEL_SECRET_KEY):
        data["zitadel-admin-api-token"] = secrets[adminapi.ZITADEL_SECRET_KEY]
    if secrets.get(adminapi.GRAFANA_SECRET_KEY):
        data["grafana-api-token"] = secrets[adminapi.GRAFANA_SECRET_KEY]
    # The system tools' sign-in (installer/sso.py, the chart's `sso`).
    for tool, key in sso.SECRET_KEYS.items():
        if secrets.get(key):
            data[f"sso-{tool}-client-secret"] = secrets[key]
    if secrets.get(sso.COOKIE_SECRET_KEY):
        data["sso-temporal-cookie-secret"] = secrets[sso.COOKIE_SECRET_KEY]
    if config.test_idp_enabled(answers):
        # The test identity providers' passwords and Keycloak's realm.
        data.update(testidp.kubernetes_secret_data(answers, secrets))
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": "swarmforge-secrets",
            "namespace": namespace,
            "labels": {"app.kubernetes.io/part-of": "swarmforge"},
        },
        "type": "Opaque",
        "stringData": data,
    }


def to_json(obj: dict) -> str:
    return json.dumps(obj, indent=2, sort_keys=True) + "\n"
