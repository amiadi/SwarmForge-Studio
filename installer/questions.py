"""The guided questions. Each one comes with a recommended default worked
out from the host (or taken from the answers file, so a re-run is just
Enter, Enter...). Non-interactive runs take every answer from the file.
Only what the installer can't find out by itself is asked."""

from __future__ import annotations

import getpass
import os

from installer import config
from installer.detect import HostInfo
from installer.preflight import port_in_use, resolves_to
from installer.ui import UI

TARGET_LABELS = {
    "compose": "Docker (docker compose) on this host",
    "swarm": "Docker Swarm (this node is a manager)",
    "k3s": "k3s on this host (recommended for Kubernetes)",
    "kubernetes": "Kubernetes cluster from kubectl's current context",
}


def ask_target(ui: UI, answers: dict, host: HostInfo) -> None:
    available = host.available_targets()
    if answers.get("target"):
        if answers["target"] not in available and ui.interactive:
            ui.warn(f"'{answers['target']}' from the answers file isn't available on this host.")
            answers["target"] = None
        else:
            return
    if not available:
        return  # the caller offers to install Docker or k3s
    if host.kube_context and "kubernetes" in available:
        TARGET_LABELS["kubernetes"] = (
            f"Kubernetes cluster '{host.kube_context}' (kubectl's current context)"
        )
    default = (
        "k3s" if "k3s" in available else ("compose" if "compose" in available else available[0])
    )
    if host.swarm_manager:
        default = "swarm"
    answers["target"] = ui.choose(
        "Where should SwarmForge run? (only what this host has is listed)",
        [(t, TARGET_LABELS[t]) for t in available],
        default,
        key="target",
    )


def ask_host_ip(ui: UI, answers: dict, host: HostInfo) -> None:
    answers["host_ip"] = ui.ask(
        "This host's address (where the SwarmForge hostnames should point)",
        answers.get("host_ip") or host.primary_ip,
        validate=config.valid_ip,
        key="host_ip",
    )


def warn_dns(ui: UI, answers: dict, hosts: list[str]) -> None:
    """Says which of `hosts` don't point at this host yet (existing DNS)."""
    for host in hosts:
        found = resolves_to(host)
        if answers["host_ip"] in found:
            ui.ok(f"{host} already points at {answers['host_ip']}")
        elif found:
            ui.warn(
                f"{host} points at {', '.join(found)}, not {answers['host_ip']}. "
                "Update the record at your DNS provider (the installer can't)."
            )
        else:
            ui.warn(
                f"{host} doesn't resolve yet. Create an A record: {host} -> {answers['host_ip']}"
            )


def ask_dns(ui: UI, answers: dict) -> None:
    dns = answers["dns"]
    ui.section("DNS: the names people use to reach SwarmForge")
    dns["mode"] = ui.choose(
        "Which DNS should SwarmForge use?",
        [
            ("existing", "A domain I already have (I create the DNS records, or they exist)"),
            (
                "internal",
                "The system's own DNS server for a private "
                "zone (doesn't change your network's DNS)",
            ),
        ],
        dns.get("mode"),
        key="dns.mode",
    )
    if dns["mode"] == "existing":
        dns["domain"] = ui.ask(
            "Your domain (SwarmForge uses api.<domain> and auth.<domain>)",
            dns.get("domain"),
            validate=config.valid_hostname,
            key="dns.domain",
        ).lower()
    else:
        dns["domain"] = ui.ask(
            "Private zone the system's DNS server answers for",
            dns.get("domain") or "swarmforge.internal",
            validate=config.valid_hostname,
            key="dns.domain",
            help_text=(
                "Pick a name that isn't a real public domain; "
                "'.internal' is reserved for exactly this."
            ),
        ).lower()
    dns["api_host"] = ui.ask(
        "API hostname",
        dns.get("api_host") or f"api.{dns['domain']}",
        validate=config.valid_hostname,
        key="dns.api_host",
    ).lower()
    dns["auth_host"] = ui.ask(
        "Sign-in (Zitadel) hostname",
        dns.get("auth_host") or f"auth.{dns['domain']}",
        validate=config.valid_hostname,
        key="dns.auth_host",
    ).lower()

    if dns["mode"] == "existing":
        warn_dns(ui, answers, [dns["api_host"], dns["auth_host"]])
    else:
        if answers["target"] == "compose":
            dns["bind_ip"] = ui.ask(
                "Address the system's DNS server listens on",
                dns.get("bind_ip") or answers["host_ip"],
                validate=config.valid_ip,
                key="dns.bind_ip",
                help_text=(
                    "Use one of this host's own addresses. It answers only for the zone above."
                ),
            )
        if config.is_kubernetes(answers):
            ui.info(
                "The system's DNS server sits on the cluster IP, port 53; nothing on this "
                "host's port 53 or in its DNS settings changes."
            )
            dns["lan"] = ui.confirm(
                f"Also answer computers on your network, at {answers['host_ip']} on a port "
                "other than 53 (for a conditional forwarder on your DNS server)?",
                bool(dns.get("lan")),
                assume=dns.get("lan"),
            )
            if not dns["lan"]:
                return

        def valid_dns_port(value: str) -> str | None:
            problem = config.valid_port(value)
            if problem is None and config.is_kubernetes(answers) and int(value) == 53:
                return (
                    "not 53 on k3s/Kubernetes: the cluster would take port 53 on every "
                    "address of this host, 127.0.0.53 included, and the host would lose its DNS"
                )
            return problem

        default_port = config.dns_port(answers)
        if config.is_kubernetes(answers) and default_port == 53:
            default_port = config.K8S_DNS_LAN_PORT  # an older install's answer
        dns["port"] = int(
            ui.ask("DNS port", str(default_port), validate=valid_dns_port, key="dns.port")
        )


def ask_tls(ui: UI, answers: dict) -> None:
    tls = answers["tls"]
    ui.section("TLS: the HTTPS certificate")
    options = [("existing", "A certificate and key I already have (PEM files)")]
    if answers["dns"]["mode"] == "existing":
        options.append(
            (
                "letsencrypt",
                "Let's Encrypt, issued and renewed automatically (needs a public domain)",
            )
        )
    options.append(
        ("internal", "The system's own certificate authority (clients must trust its CA once)")
    )
    default = tls.get("mode") or (
        "letsencrypt" if answers["dns"]["mode"] == "existing" else "internal"
    )
    tls["mode"] = ui.choose("Which certificate?", options, default, key="tls.mode")
    if tls["mode"] == "existing":
        tls["cert_file"] = os.path.abspath(
            os.path.expanduser(
                ui.ask(
                    "Certificate file (PEM, full chain)",
                    tls.get("cert_file"),
                    validate=config.valid_file,
                    key="tls.cert_file",
                )
            )
        )
        tls["key_file"] = os.path.abspath(
            os.path.expanduser(
                ui.ask(
                    "Private key file (PEM, unencrypted)",
                    tls.get("key_file"),
                    validate=config.valid_file,
                    key="tls.key_file",
                )
            )
        )
    elif tls["mode"] == "letsencrypt":
        tls["email"] = ui.ask(
            "Email for Let's Encrypt expiry notices",
            tls.get("email"),
            validate=config.valid_email,
            key="tls.email",
        )
        if not config.is_kubernetes(answers):
            ui.info("Let's Encrypt must reach this host on ports 80 and 443 from the internet.")


def ask_postgres(ui: UI, answers: dict, provided: dict) -> None:
    pg = answers["postgres"]
    ui.section("Postgres: where SwarmForge, Temporal and Zitadel keep their data")
    pg["mode"] = ui.choose(
        "Which Postgres?",
        [
            ("bundled", "The system's own Postgres (a container with its own volume)"),
            ("external", "An existing Postgres server I run"),
        ],
        pg.get("mode") or "bundled",
        key="postgres.mode",
    )
    if pg["mode"] == "external":
        pg["host"] = ui.ask("Postgres host", pg.get("host"), key="postgres.host")
        pg["port"] = int(
            ui.ask(
                "Postgres port",
                str(pg.get("port") or 5432),
                validate=config.valid_port,
                key="postgres.port",
            )
        )
        pg["user"] = ui.ask(
            "Postgres user (needs CREATEDB, or create databases "
            "swarmforge, zitadel, temporal and temporal_visibility first)",
            pg.get("user") or "postgres",
            key="postgres.user",
        )
        pg["sslmode"] = ui.choose(
            "TLS to Postgres",
            [(m, m) for m in config.SSLMODES],
            pg.get("sslmode") or "require",
            key="postgres.sslmode",
        )
        password = os.environ.get("SWARMFORGE_DB_PASSWORD") or provided.get("db_password")
        if ui.interactive and not password:
            password = ui.ask("Postgres password", None, secret=True, key="postgres.password")
        if not password:
            raise config_missing("SWARMFORGE_DB_PASSWORD (the external Postgres password)")
        provided["db_password"] = password


def config_missing(what: str):
    from installer.ui import MissingAnswer

    return MissingAnswer(f"no value for {what}")


def ask_ports(ui: UI, answers: dict, our_ports: set[int]) -> None:
    if config.is_kubernetes(answers):
        return
    ports = answers["ports"]
    for name, fallback in (("http", 8080), ("https", 8443)):
        port = int(ports.get(name) or (80 if name == "http" else 443))
        used = port_in_use(port, "tcp")
        if used and port not in our_ports and ui.interactive:
            ui.warn(f"Port {port} is already used on {used}. SwarmForge won't touch what's there.")
            port = int(
                ui.ask(
                    f"Port for {name.upper()} instead",
                    str(fallback),
                    validate=config.valid_port,
                    key=f"ports.{name}",
                )
            )
        ports[name] = port


def ask_images(ui: UI, answers: dict, host: HostInfo) -> None:
    images = answers["images"]
    if not ui.interactive:
        return
    if images.get("source") == "build" and not host.docker:
        images["source"] = "registry"
    if images["source"] == "registry":
        images["api"] = ui.ask("API image (registry/name:tag)", images.get("api"), key="images.api")
        images["worker"] = ui.ask(
            "Worker image (registry/name:tag)", images.get("worker"), key="images.worker"
        )
    if (
        answers["target"] == "kubernetes"
        and images["source"] == "build"
        and host.kube_flavor not in ("k3d", "kind", "k3s")
    ):
        images["push_registry"] = ui.ask(
            "The cluster can't see images built here. Registry to push them to (e.g. ghcr.io/you)",
            images.get("push_registry"),
            key="images.push_registry",
        )


def ask_observability(ui: UI, answers: dict) -> None:
    obs = answers["observability"]
    ui.section("Monitoring")
    ui.info(
        "Prometheus collects and stores the metrics, Loki the logs and Tempo the traces; "
        "Grafana shows them in ready-made dashboards and alerts."
    )
    obs["enabled"] = ui.confirm(
        "Deploy monitoring (Prometheus, Loki, Tempo and Grafana) with the stack?",
        bool(obs.get("enabled", True)),
        assume=bool(obs.get("enabled", True)),
    )
    if not obs["enabled"]:
        return
    obs["grafana_host"] = ui.ask(
        "Grafana hostname",
        config.grafana_host(answers),
        validate=config.valid_hostname,
        key="observability.grafana_host",
    ).lower()
    obs["retention_days"] = int(
        ui.ask(
            "Days to keep metrics, logs and traces",
            str(obs.get("retention_days") or 14),
            validate=lambda v: (
                None if v.isdigit() and 1 <= int(v) <= 3650 else "a whole number of days, 1-3650"
            ),
            key="observability.retention_days",
        )
    )
    if answers["dns"]["mode"] == "existing":
        warn_dns(ui, answers, [obs["grafana_host"]])


def ask_system_tools(ui: UI, answers: dict) -> None:
    """One sign-in for Grafana and the Temporal UI (installer/sso.py)."""
    tools = answers["system_tools"]
    if not answers.get("seed", True):
        # The sign-in builds on the organization the seed creates.
        tools["single_sign_on"] = False
        tools["temporal_ui"] = False
        return
    ui.section("System tools: Grafana and the Temporal UI")
    ui.info(
        "System administrators sign in to Grafana and the Temporal UI with their SwarmForge "
        "account; everyone else is turned away."
    )
    tools["single_sign_on"] = ui.confirm(
        "Sign in to the system tools through SwarmForge's login?",
        bool(tools.get("single_sign_on", True)),
        assume=bool(tools.get("single_sign_on", True)),
    )
    if not tools["single_sign_on"]:
        tools["temporal_ui"] = False
        return
    tools["temporal_ui"] = ui.confirm(
        "Deploy the Temporal UI (workflows and their history), for system administrators?",
        bool(tools.get("temporal_ui", True)),
        assume=bool(tools.get("temporal_ui", True)),
    )
    if not tools["temporal_ui"]:
        return
    tools["temporal_host"] = ui.ask(
        "Temporal UI hostname",
        config.temporal_host(answers),
        validate=config.valid_hostname,
        key="system_tools.temporal_host",
    ).lower()
    if answers["dns"]["mode"] == "existing":
        warn_dns(ui, answers, [tools["temporal_host"]])


def ask_kubernetes(ui: UI, answers: dict) -> None:
    if not config.is_kubernetes(answers):
        return
    kube = answers["kubernetes"]
    kube["namespace"] = ui.ask(
        "Kubernetes namespace",
        kube.get("namespace") or "swarmforge",
        validate=lambda v: None if config.valid_hostname(v + ".x") is None else "not a valid name",
        key="kubernetes.namespace",
    )


def ask_admin(ui: UI, answers: dict) -> None:
    if not answers.get("seed", True) or not ui.interactive:
        return
    ui.section("First SwarmForge admin")
    ui.info("The installer creates the SwarmForge organization, project, roles and an admin user.")
    admin = answers["admin"]
    email = ui._input("? Admin email (Enter = the seed script's default): ").strip()
    if email:
        while config.valid_email(email):
            email = ui._input("? Admin email: ").strip()
        admin["email"] = email
        username = ui._input("? Admin username (Enter = same as the email): ").strip()
        admin["username"] = username or email


def ask_email(ui: UI, answers: dict, provided: dict, saved: dict | None = None) -> None:
    email = answers.setdefault("email", {})
    saved = saved or {}
    if ui.interactive:
        ui.section("Email: how Zitadel sends invitations and password resets (optional)")
        ui.info("Without a mail server, a member invitation comes back as a link to pass on.")
        email["mode"] = ui.choose(
            "Send email through",
            [
                ("none", "No mail server for now (invitations as links)"),
                ("gmail", "A Gmail account (free; needs an app password)"),
                ("smtp", "Another SMTP server"),
            ],
            email.get("mode") or "none",
            key="email.mode",
        )
    mode = email.get("mode") or "none"
    if mode == "none":
        return
    if mode == "gmail":
        ui.info(
            "Gmail needs 2-Step Verification and an app password "
            "(https://myaccount.google.com/apppasswords); a free account sends to at most "
            "500 recipients a day. See docs/deployment/email.md."
        )
        email["address"] = ui.ask(
            "Gmail address to send from",
            email.get("address"),
            validate=config.valid_email,
            key="email.address",
        )
        label = "Gmail app password (16 letters)"
    else:
        email["host"] = ui.ask(
            "SMTP server, host:port",
            email.get("host"),
            validate=lambda v: None if ":" in v else "add the port, like smtp.example.com:587",
            key="email.host",
        )
        if ui.interactive:
            email["user"] = ui._input(
                f"? SMTP login [{email.get('user') or 'none'}]: "
            ).strip() or (email.get("user") or "")
        email["sender"] = ui.ask(
            "From address", email.get("sender"), validate=config.valid_email, key="email.sender"
        )
        label = "SMTP password"
    if mode == "gmail" or email.get("user"):
        password = os.environ.get("SWARMFORGE_SMTP_PASSWORD") or provided.get("smtp_password")
        if ui.interactive and not password:
            if saved.get("smtp_password"):
                password = getpass.getpass(f"? {label} (Enter = keep the saved one): ").strip()
            else:
                password = ui.ask(label, None, secret=True, key="email.password")
        if not password and not saved.get("smtp_password"):
            raise config_missing("SWARMFORGE_SMTP_PASSWORD (the mail password)")
        if password:
            provided["smtp_password"] = password
    if ui.interactive:
        test_to = ui._input("? Send a test email to (Enter = no test): ").strip()
        while test_to and config.valid_email(test_to):
            test_to = ui._input("? Test email address (Enter = no test): ").strip()
        email["test_to"] = test_to or None


def ask_all(
    ui: UI,
    answers: dict,
    host: HostInfo,
    provided: dict,
    our_ports: set[int],
    saved: dict | None = None,
) -> dict:
    ask_host_ip(ui, answers, host)
    ask_dns(ui, answers)
    ask_observability(ui, answers)
    ask_system_tools(ui, answers)
    ask_tls(ui, answers)
    ask_postgres(ui, answers, provided)
    ask_ports(ui, answers, our_ports)
    ask_images(ui, answers, host)
    ask_kubernetes(ui, answers)
    ask_admin(ui, answers)
    ask_email(ui, answers, provided, saved)
    return answers
