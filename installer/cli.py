"""`./install.sh [install|render|status|uninstall] [options]`

install    check the host, ask what's needed, deploy, check health, seed
render     write the deployment files only (compose env / Helm values)
status     show what's running and run the health check once
uninstall  remove the stack (data volumes are kept unless --purge)
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from installer import (
    __version__,
    adminapi,
    config,
    health,
    hostsetup,
    mailserver,
    members,
    preflight,
    questions,
    sso,
    testidp,
)
from installer.detect import detect
from installer.runner import CommandError, Runner
from installer.state import Workdir, default_workdir
from installer.targets import Context, DeployError, make_target
from installer.targets.docker import published_ports
from installer.ui import UI, MissingAnswer

REPO = Path(__file__).resolve().parent.parent

EXIT_OK, EXIT_ERROR, EXIT_ANSWERS, EXIT_PREFLIGHT, EXIT_DEPLOY = 0, 1, 2, 3, 4
# The stack runs, but a setup step the answers ask for (email, sign-in, ...)
# failed: see unfinished_steps.
EXIT_UNFINISHED = 5


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="install.sh",
        description="SwarmForge Studio installer: Docker, Docker Swarm, k3s or Kubernetes.",
    )
    parser.add_argument(
        "--version", action="version", version=f"swarmforge-installer {__version__}"
    )
    sub = parser.add_subparsers(dest="command")
    for name, text in (
        ("install", "check the host, ask, deploy, check health, seed (default)"),
        ("render", "write the deployment files only"),
        ("status", "show what's running and check health once"),
        ("uninstall", "remove the stack"),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument(
            "--answers", type=Path, help="answers file (JSON); default: the work directory's"
        )
        p.add_argument(
            "--workdir",
            type=Path,
            help="work directory (default ~/.swarmforge or $SWARMFORGE_WORKDIR)",
        )
        p.add_argument(
            "--non-interactive",
            action="store_true",
            help="ask nothing: every answer comes from the answers file",
        )
        p.add_argument("--yes", "-y", action="store_true", help="don't ask for the final go-ahead")
        p.add_argument(
            "--dry-run",
            action="store_true",
            help="show what would be done (writes only to the work directory)",
        )
        p.add_argument(
            "--target", choices=config.TARGETS, help="override the answers file's target"
        )
        if name == "install":
            p.add_argument(
                "--skip-internet-check", action="store_true", help="don't check registry access"
            )
            p.add_argument(
                "--health-timeout", type=int, default=900, help="seconds to wait for health (900)"
            )
            p.add_argument(
                "--rotate-members-token",
                action="store_true",
                help="give the member-management service account a new token now "
                "(the old one stops working)",
            )
        if name == "uninstall":
            p.add_argument(
                "--purge",
                action="store_true",
                help="also delete the data volumes (databases, certificates in the stack)",
            )
    if not argv or argv[0].startswith("-") and argv[0] not in ("-h", "--help", "--version"):
        argv = ["install", *argv]
    return parser.parse_args(argv)


def setup(args: argparse.Namespace) -> tuple[UI, Workdir, Runner, dict]:
    interactive = not args.non_interactive and sys.stdin.isatty()
    ui = UI(interactive)
    workdir = Workdir(args.workdir or default_workdir())
    workdir.ensure()
    runner = Runner(workdir.log_file, dry_run=args.dry_run)
    answers_path = args.answers or (workdir.answers_file if workdir.answers_file.exists() else None)
    answers = config.load_answers(answers_path)
    if args.target:
        answers["target"] = args.target
    runner.log(f"--- swarmforge-installer {__version__}: {args.command}")
    return ui, workdir, runner, answers


def show_host(ui: UI, host) -> None:
    ui.heading("This host")
    ui.info(
        f"{host.os_name} {host.arch}, address {host.primary_ip}"
        + (", running as root" if host.is_root else "")
    )
    if host.docker:
        ui.ok(
            f"Docker {host.docker_version}"
            + (" with compose v2" if host.compose_v2 else " (no compose v2)")
            + (", Swarm manager" if host.swarm_manager else "")
        )
    if host.k3s:
        ui.ok("k3s is running")
    if host.kube_reachable:
        ui.ok(f"kubectl reaches the cluster '{host.kube_context}'")
    for note in host.notes:
        ui.warn(note)


def show_preflight(ui: UI, report: preflight.Report) -> None:
    ui.heading("Pre-flight checks")
    for check in report.checks:
        {"ok": ui.ok, "warn": ui.warn, "fail": ui.fail}[check.status](check.message)


def plan_summary(ui: UI, answers: dict) -> None:
    ui.heading("The plan")
    dns, tls, pg = answers["dns"], answers["tls"], answers["postgres"]
    ui.info(f"Target:    {answers['target']}")
    ui.info(f"API:       {config.api_url(answers)}")
    ui.info(f"Sign-in:   {config.auth_url(answers)}")
    ui.info(
        "DNS:       "
        + (
            "your existing DNS (you create the records)"
            if dns["mode"] == "existing"
            else f"the system's own DNS server for {dns['domain']} on the cluster's own "
            "address (a ClusterIP; nothing on the host's port 53)"
            + (
                f", and for your network on port {config.dns_port(answers)}"
                if config.dns_on_lan(answers)
                else ""
            )
            if config.is_kubernetes(answers)
            else f"the system's own DNS server for {dns['domain']} on port "
            f"{config.dns_port(answers)}"
        )
    )
    ui.info(
        "TLS:       "
        + {
            "existing": "your certificate",
            "letsencrypt": "Let's Encrypt",
            "internal": "the system's own CA",
        }[tls["mode"]]
    )
    ui.info(
        "Postgres:  "
        + ("the system's own" if pg["mode"] == "bundled" else f"{pg['host']}:{pg['port']}")
    )
    ui.info(
        "Images:    "
        + (
            "built here from this checkout"
            if answers["images"]["source"] == "build"
            else f"{answers['images']['api']}, {answers['images']['worker']}"
        )
    )
    mail = answers.get("email") or {}
    ui.info(
        "Email:     "
        + {
            "gmail": f"Gmail, as {mail.get('address')}",
            "smtp": f"{mail.get('host')}, as {mail.get('sender')}",
        }.get(mail.get("mode") or "none", "none (member invitations come back as links)")
    )
    if config.test_idp_enabled(answers):
        ui.info(
            f"Test IdPs: Samba AD (LDAP, private network only) and Keycloak at "
            f"{config.keycloak_url(answers)}; test stand-ins, not for production"
        )
    ui.info(
        "Nothing outside the SwarmForge stack is changed: it uses its own network/namespace, the "
        "ports above, and no host DNS or firewall settings."
    )


def dns_instructions(ui: UI, answers: dict, cluster_ip: str | None = None) -> None:
    dns = answers["dns"]
    ip = answers["host_ip"]
    ui.heading("DNS")
    if dns["mode"] == "existing":
        ui.info("At your DNS provider, these records must exist:")
        for host in config.public_hosts(answers):
            ui.info(f"  {host}  A  {ip}")
        return
    hosts_line = f"  {ip} {' '.join(config.public_hosts(answers))}"
    if config.is_kubernetes(answers):
        # The DNS server is only on the cluster's own address, so it never
        # takes the host's port 53 (where systemd-resolved and the like
        # answer the host's own lookups). Nothing on the host is changed.
        where = cluster_ip or "the cluster IP of the swarmforge-dns Service"
        ui.info(
            f"The system's DNS server answers for {dns['domain']} only, at {where} port 53, "
            "the cluster's own address. Your host's DNS settings were not changed."
        )
        if not config.dns_on_lan(answers):
            ui.info("On this host and other machines, add the hostnames to /etc/hosts:")
            ui.info(hosts_line)
            ui.info(
                "(Don't point a network interface's DNS at the cluster IP with resolvectl: "
                "if it's the host's only interface, the host stops resolving other names.)"
            )
            return
    server = dns.get("bind_ip") or ip
    port = config.dns_port(answers)
    ui.info(f"The system's DNS server at {server} port {port} answers for {dns['domain']} only.")
    ui.info("Point your network's DNS at it for that one zone (a conditional forwarder), e.g.:")
    ui.info(
        f"  dnsmasq:          server=/{dns['domain']}/{server}"
        + (f"#{port}" if int(port) != 53 else "")
    )
    if int(port) == 53:
        ui.info(
            f"  Windows Server:   Add-DnsServerConditionalForwarderZone -Name {dns['domain']} "
            f"-MasterServers {server}"
        )
    else:
        ui.info(
            "  Windows Server:   its conditional forwarders use port 53 only; create the "
            f"records instead (the hostnames, A {ip})"
        )
    ui.info("For a single machine, /etc/hosts lines work too:")
    ui.info(hosts_line)


def members_line(ui: UI, state: dict | None) -> None:
    expires = ((state or {}).get("members") or {}).get("expires", "")
    if expires:
        ui.info(
            f"Members:  /v1/members works (its Zitadel token is valid until {expires[:10]}; "
            "running the installer in its last 30 days renews it)"
        )
    else:
        ui.info("Members:  not set up yet; /v1/members answers 501 (docs/deployment/members.md)")


def sso_line(ui: UI, answers: dict, tools: dict) -> None:
    missing = [t for t in sso.wanted(answers) if t not in tools]
    if missing:
        names = " and ".join("Grafana" if t == "grafana" else "the Temporal UI" for t in missing)
        ui.info(
            f"Tools:    the shared sign-in for {names} isn't set up yet "
            "(docs/deployment/sso.md)"
        )


def summary(
    ui: UI,
    answers: dict,
    workdir: Workdir,
    ca: Path | None,
    seed_result: dict | None,
    state: dict | None = None,
    cluster_ip: str | None = None,
) -> None:
    ui.heading("SwarmForge is running")
    ui.info(f"API:      {config.api_url(answers)}   (health: /healthz, /readyz, docs: /docs)")
    if sso.web_client_id(answers, state or {}):
        web = f"{config.api_url(answers)}/app/"
        ui.info(f"Web:      {web}   (sign in with your SwarmForge account)")
    else:
        ui.info("Web:      the web interface's sign-in isn't set up yet (docs/deployment/sso.md)")
    ui.info(f"Sign-in:  {config.auth_url(answers)}/ui/console")
    tools = sso.ready(answers, workdir.load_secrets(), state or {})
    if config.observability_enabled(answers):
        if "grafana" in tools:
            ui.info(
                f"Grafana:  {config.grafana_url(answers)}   (sign in with your SwarmForge "
                "account; system admins only)"
            )
        else:
            ui.info(
                f"Grafana:  {config.grafana_url(answers)}   (user 'admin', password = "
                "grafana_admin_password in secrets.json)"
            )
    if "temporal" in tools:
        ui.info(
            f"Temporal: {config.temporal_ui_url(answers)}   (sign in with your SwarmForge "
            "account; system admins only)"
        )
    sso_line(ui, answers, tools)
    members_line(ui, state)
    if config.test_idp_enabled(answers):
        ui.heading("Test identity providers")
        for line in testidp.summary_lines(answers):
            ui.info(line)
    if ca:
        ui.heading("Trust the system's CA")
        ui.info(f"Certificates are signed by the system's own CA: {ca}")
        ui.info(
            "Install it once on every machine and browser "
            "that uses SwarmForge, e.g. on Debian/Ubuntu:"
        )
        ui.info(
            f"  sudo cp {ca} /usr/local/share/ca-certificates/swarmforge-ca.crt "
            "&& sudo update-ca-certificates"
        )
    dns_instructions(ui, answers, cluster_ip)
    ui.heading("Credentials")
    ui.info(
        f"Kept in {workdir.secrets_file} (mode 0600). Back up the work directory {workdir.path};"
    )
    ui.info("losing its secrets.json means losing the keys that encrypt stored provider keys.")
    ui.info(
        "Zitadel's instance admin: user 'zitadel-admin', "
        "password = zitadel_admin_password in secrets.json"
    )
    if seed_result:
        ui.heading("First SwarmForge admin (shown once, not saved anywhere)")
        ui.info(f"Username: {seed_result.get('username')}")
        ui.info(f"Password: {seed_result.get('password')}")
        ui.info("You'll be asked to change it at first sign-in.")


def unfinished_steps(answers: dict, secrets: dict, state: dict) -> list[str]:
    """The setup steps after the deploy that the answers ask for but that
    didn't get done (each warned as it failed). The stack runs without
    them, but the install isn't what the answers describe."""
    if not (state.get("seed") or {}).get("project_id"):
        return []
    missing = []
    if not secrets.get(members.SECRET_KEY):
        missing.append("member management (/v1/members answers 501)")
    if mailserver.wanted(answers) and mailserver.member_invites(state) != "email":
        missing.append("email (Zitadel's mail server; invitations come back as links)")
    if not sso.web_client_id(answers, state):
        missing.append("the web interface's sign-in")
    if config.single_sign_on(answers):
        absent = sorted(set(sso.wanted(answers)) - set(sso.ready(answers, secrets, state)))
        if absent:
            missing.append("single sign-on for " + ", ".join(absent))
    if not secrets.get(adminapi.ZITADEL_SECRET_KEY):
        missing.append("the system admin API's Zitadel account")
    if config.observability_enabled(answers) and not secrets.get(adminapi.GRAFANA_SECRET_KEY):
        missing.append("the system admin API's Grafana account")
    if "individual" in config.signup_kinds(answers) and not (state.get("signup") or {}).get(
        "individuals_org_id"
    ):
        missing.append("sign-up for individuals")
    return missing


def run_install(args: argparse.Namespace) -> int:
    ui, workdir, runner, answers = setup(args)
    host = detect(runner)
    show_host(ui, host)

    if not host.available_targets() or (
        answers.get("target")
        and answers["target"] not in host.available_targets()
        and not ui.interactive
    ):
        if not host.available_targets():
            try:
                installed = hostsetup.offer_runtime(ui, runner, answers, host, workdir.path / "bin")
            except (hostsetup.HostSetupError, CommandError, OSError) as exc:
                ui.fail(str(exc))
                return EXIT_PREFLIGHT
            if not installed:
                ui.fail(
                    "No Docker or Kubernetes to deploy to. "
                    "Install one, then run the installer again."
                )
                return EXIT_PREFLIGHT
            host = detect(runner)
        if answers.get("target") not in host.available_targets():
            ui.fail(
                f"The target '{answers.get('target')}' isn't available on this host "
                f"(available: {', '.join(host.available_targets()) or 'none'})."
            )
            return EXIT_PREFLIGHT

    provided: dict[str, str] = {}
    our_ports = published_ports(runner) if host.docker else set()
    try:
        questions.ask_target(ui, answers, host)
        questions.ask_all(ui, answers, host, provided, our_ports, workdir.load_secrets())
    except MissingAnswer as exc:
        ui.fail(
            f"Missing answer: {exc}. Add it to the answers file (see docs/deployment/README.md)."
        )
        return EXIT_ANSWERS
    errors = config.validate(answers)
    if errors:
        ui.heading("The answers have problems")
        for error in errors:
            ui.fail(error)
        return EXIT_ANSWERS

    report = preflight.run_preflight(
        answers,
        host,
        workdir.path,
        our_ports=our_ports,
        check_internet=not args.skip_internet_check,
    )
    show_preflight(ui, report)
    if report.failed:
        ui.say()
        ui.fail(
            "Stopping before any change: fix the failed checks above and run the installer again."
        )
        return EXIT_PREFLIGHT

    plan_summary(ui, answers)
    if not ui.confirm("Go ahead?", True, assume=True if (args.yes or not ui.interactive) else None):
        ui.info("Nothing was changed.")
        return EXIT_OK

    config.save_answers(answers, workdir.answers_file)
    secrets = workdir.ensure_secrets(provided)
    if config.test_idp_enabled(answers) and testidp.ensure_secrets(secrets):
        workdir.save_secrets(secrets)
    runner.add_secrets(secrets.values())
    state = workdir.first_install_state(workdir.load_state())
    workdir.save_state(state)
    ctx = Context(
        ui=ui,
        runner=runner,
        workdir=workdir,
        answers=answers,
        secrets=secrets,
        state=state,
        host=host,
        repo=REPO,
    )
    target = make_target(ctx)
    previous = state.get("last_good")
    seed_result = None
    ca = None
    try:
        ui.heading("Deploying")
        ca = target.prepare_tls()
        ctx.images = target.resolve_images()
        target.deploy()
        if args.dry_run:
            ui.info("Dry run: stopping before the health check.")
            return EXIT_OK
        check_health(ui, answers, target, ca, args.health_timeout)
        restart_for: list[str] = []
        if answers.get("seed", True) and not state.get("seed"):
            ui.heading("Setting up the SwarmForge organization, project, roles and admin")
            seed_result = target.seed()
            state["seed"] = {
                k: seed_result.get(k) for k in ("org_id", "project_id", "user_id", "username")
            }
            workdir.save_state(state)
            ui.ok(f"Organization {state['seed']['org_id']} created")
            restart_for.append("the organization's id")
        if ensure_members(ui, target, secrets, state, workdir, force=args.rotate_members_token):
            restart_for.append("the member-management token")
        if apply_email(ui, target, answers, secrets, state, workdir):
            restart_for.append("the new invitation mode")
        if ensure_sso(ui, target, answers, secrets, state, workdir):
            restart_for.append("the shared sign-in settings")
        if ensure_admin_api(ui, target, answers, secrets, state, workdir):
            restart_for.append("the system admin API's tokens")
        if ensure_signup(ui, target, answers, secrets, state, workdir):
            restart_for.append("the sign-up settings")
        if restart_for:
            ui.info("Restarting the API with " + " and ".join(restart_for) + "...")
            target.deploy()
            check_health(ui, answers, target, ca, args.health_timeout)
    except (DeployError, CommandError, OSError, ValueError) as exc:
        ui.fail(str(exc))
        details = target.diagnostics() if not args.dry_run else ""
        if details:
            runner.log("diagnostics:\n" + details)
            shown = runner.redact(details)
            if len(shown) > 4000:  # keep the container table and the last log lines
                shown = shown[:1500] + "\n...\n" + shown[-2500:]
            ui.say(shown)
        target.rollback(previous)
        ui.fail(
            f"The install didn't finish; see {workdir.log_file}. Fix the cause and run it again "
            "(re-runs are safe)."
        )
        return EXIT_DEPLOY

    state["last_good"] = target.snapshot()
    state["last_install"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    workdir.save_state(state)
    try:
        cluster_ip = target.dns_address()
    except (CommandError, OSError):
        cluster_ip = None
    summary(ui, answers, workdir, ca, seed_result, state, cluster_ip)
    unfinished = unfinished_steps(answers, secrets, state)
    if unfinished:
        ui.heading("Not finished")
        for step in unfinished:
            ui.fail(f"Not set up: {step}.")
        ui.fail(
            "The stack runs, but these steps failed (see the warnings above and "
            f"{workdir.log_file}). Fix the cause and run the installer again (re-runs are safe). "
            "If Zitadel's one-time admin token has expired and there's no admin API account "
            "yet, set ZITADEL_SEED_PAT to an instance admin's token."
        )
        return EXIT_UNFINISHED
    return EXIT_OK


def health_cafile(answers: dict, ca: Path | None) -> str | None:
    if ca:
        return str(ca)
    return answers["tls"].get("ca_file") or None


def check_health(ui: UI, answers: dict, target, ca: Path | None, timeout: int) -> None:
    ui.heading("Health check (over HTTPS, the way clients connect)")
    ok, results = health.wait_healthy(
        answers,
        target.health_address(),
        cafile=health_cafile(answers, ca),
        timeout_s=timeout,
        say=ui.say,
    )
    if not ok:
        failed = ", ".join(
            f"{name}: {result}" for name, result in results.items() if result != "ok"
        )
        raise DeployError(f"the stack didn't become healthy in {timeout}s ({failed})")


def ensure_members(
    ui: UI, target, secrets: dict, state: dict, workdir, force: bool = False
) -> bool:
    """Makes sure org member management has its Zitadel service account
    and a token that isn't about to expire (installer/members.py). A
    failure here doesn't undo the install: /v1/members answers 501 until
    a re-run succeeds, and the warning says how. Returns True when the
    API has to be given a new token."""
    ui.heading("Member management (Zitadel service account)")
    admin = target.optional_admin_token()
    current = secrets.get(members.SECRET_KEY, "")
    result = target.run_members_setup(
        members.script_args(force=force), admin + "\n" + current + "\n"
    )
    progress = target.run.redact((result.stderr or "").strip())
    if progress:
        ui.say(progress)
    try:
        if result.returncode != 0:
            raise ValueError("the member-management step failed (see above)")
        outcome = members.parse_result(result.stdout or "")
    except ValueError as exc:
        ui.warn(str(exc))
        ui.warn(
            "Member management (/v1/members) isn't set up. If Zitadel's one-time admin token "
            "has expired, run the installer again with ZITADEL_SEED_PAT set to an instance "
            "admin's token (docs/deployment/members.md)."
        )
        return False
    if outcome.get("token"):
        target.run.add_secrets([outcome["token"]])
    changed = members.record(outcome, secrets, state)
    workdir.save_secrets(secrets)
    workdir.save_state(state)
    if changed:
        ui.ok(f"Member management has a new token (valid until {outcome.get('expires', '?')}).")
    else:
        ui.ok(f"Member management is set up (token valid until {outcome.get('expires', '?')}).")
    return changed


def ensure_sso(ui: UI, target, answers: dict, secrets: dict, state: dict, workdir) -> bool:
    """Sets up (or keeps in step) the one sign-in for Grafana and the
    Temporal UI, and the web interface's sign-in app (installer/sso.py).
    A failure here doesn't undo the install: Grafana keeps its own login,
    the Temporal UI and the web interface wait, and the warning says how
    to finish. Returns True when the stack has to be redeployed to use new
    sign-in settings."""
    if not (state.get("seed") or {}).get("project_id"):
        return False
    tools_sso = config.single_sign_on(answers)
    if not tools_sso and not sso.needs_setup(answers, secrets, state):
        return False
    ui.heading(
        "One sign-in for the web interface, Grafana and the Temporal UI"
        if tools_sso
        else "Sign-in for the web interface"
    )
    sso.ensure_cookie_secret(secrets)
    target.run.add_secrets([secrets[sso.COOKIE_SECRET_KEY]])
    workdir.save_secrets(secrets)
    admin = target.optional_admin_token()
    setup = sso.needs_setup(answers, secrets, state)
    if setup and not admin:
        ui.warn(
            "The sign-in for the web interface and the system tools needs an instance admin's "
            "token for this "
            "step, and Zitadel's one-time token has expired. Run the installer again with "
            "ZITADEL_SEED_PAT set to an instance admin's token (docs/deployment/sso.md)."
        )
        return False
    sync_only = not setup and not admin
    if sync_only and not secrets.get(members.SECRET_KEY):
        return False
    result = target.run_sso_setup(
        sso.script_args(answers, secrets, state, sync_only=sync_only),
        admin + "\n" + secrets.get(members.SECRET_KEY, "") + "\n",
    )
    progress = target.run.redact((result.stderr or "").strip())
    if progress:
        ui.say(progress)
    try:
        if result.returncode != 0:
            raise ValueError("the single sign-on step failed (see above)")
        outcome = sso.parse_result(result.stdout or "")
    except ValueError as exc:
        ui.warn(str(exc))
        ui.warn(
            "The web interface can't sign in, Grafana keeps its own login and the Temporal UI "
            "isn't deployed until this step works. Fix the cause and run the installer again "
            "(docs/deployment/sso.md)."
        )
        return False
    target.run.add_secrets(
        [t.get("client_secret", "") for t in (outcome.get(k) or {} for k in sso.SECRET_KEYS)]
    )
    changed = sso.record(outcome, secrets, state)
    workdir.save_secrets(secrets)
    workdir.save_state(state)
    if outcome.get("web"):
        ui.ok(f"The web interface signs in through Zitadel ({sso.web_url(answers)}/app/).")
    if tools_sso:
        admins = len(outcome.get("system_admins") or [])
        ui.ok(f"Grafana and the Temporal UI sign in through Zitadel ({admins} system admin(s)).")
    return changed


def ensure_admin_api(ui: UI, target, answers: dict, secrets: dict, state: dict, workdir) -> bool:
    """Makes sure the system admin API (/v1/admin/*) has its two service
    accounts: Zitadel's instance settings and, with monitoring on,
    Grafana (installer/adminapi.py). A failure here doesn't undo the
    install: the endpoints that need the missing token answer 501 and the
    warning says how to finish. Returns True when the API has to be given
    a new token."""
    if not (state.get("seed") or {}).get("project_id"):
        return False
    ui.heading("System admin API (Zitadel and Grafana service accounts)")
    changed = False
    admin = target.optional_admin_token()
    current = secrets.get(adminapi.ZITADEL_SECRET_KEY, "")
    if admin or current:
        changed |= _admin_api_step(
            ui, target, "zitadel", admin + "\n" + current + "\n", secrets, state, workdir
        )
    else:
        ui.warn(
            "The system admin API can't change Zitadel's settings yet: making its service "
            "account needs an instance admin's token, and Zitadel's one-time token has expired. "
            "Run the installer again with ZITADEL_SEED_PAT set to an instance admin's token "
            "(docs/deployment/admin-api.md)."
        )
    if config.observability_enabled(answers):
        password = secrets.get("grafana_admin_password", "")
        current = secrets.get(adminapi.GRAFANA_SECRET_KEY, "")
        changed |= _admin_api_step(
            ui, target, "grafana", password + "\n" + current + "\n", secrets, state, workdir
        )
    return changed


def ensure_signup(ui: UI, target, answers: dict, secrets: dict, state: dict, workdir) -> bool:
    """With individuals allowed to sign up, makes sure the Zitadel org
    their accounts live in exists (deploy/ensure_signup.py) and keeps its
    id. A failure here doesn't undo the install: individuals just can't
    sign up until it works. Returns True when the API has to be given the
    id."""
    if "individual" not in config.signup_kinds(answers):
        return False
    ui.heading("Sign-up (the individuals' organization)")
    token = secrets.get(adminapi.ZITADEL_SECRET_KEY, "")
    if not token:
        ui.warn(
            "Individuals can't sign up yet: making their organization needs the system "
            "admin API's Zitadel account, which isn't set up (see the warning above)."
        )
        return False
    known = (state.get("signup") or {}).get("individuals_org_id", "")
    args = ["--json"] + (["--org-id", known] if known else [])
    result = target.run_admin_api_setup("signup", args, token + "\n")
    progress = target.run.redact((result.stderr or "").strip())
    if progress:
        ui.say(progress)
    try:
        if result.returncode != 0:
            raise ValueError("the sign-up step failed (see above)")
        outcome = members.parse_result(result.stdout or "")
        org_id = str(outcome["org_id"])
    except (ValueError, KeyError) as exc:
        ui.warn(str(exc))
        ui.warn(
            "Individuals can't sign up until this step works; organizations still can. "
            "Fix the cause and run the installer again (docs/deployment/signup.md)."
        )
        return False
    state["signup"] = {"individuals_org_id": org_id}
    workdir.save_state(state)
    ui.ok(f"Individuals who sign up are kept in organization {org_id}.")
    return org_id != known


def _admin_api_step(
    ui: UI, target, kind: str, input_text: str, secrets: dict, state: dict, workdir
) -> bool:
    label = "Zitadel" if kind == "zitadel" else "Grafana"
    result = target.run_admin_api_setup(kind, adminapi.script_args(), input_text)
    progress = target.run.redact((result.stderr or "").strip())
    if progress:
        ui.say(progress)
    try:
        if result.returncode != 0:
            raise ValueError(f"the admin API's {label} step failed (see above)")
        outcome = adminapi.parse_result(result.stdout or "")
    except ValueError as exc:
        ui.warn(str(exc))
        ui.warn(
            f"The system admin API can't reach {label}'s settings until this step works "
            "(those endpoints answer 501). Fix the cause and run the installer again "
            "(docs/deployment/admin-api.md)."
        )
        return False
    if outcome.get("token"):
        target.run.add_secrets([outcome["token"]])
    changed = adminapi.record(kind, outcome, secrets, state)
    workdir.save_secrets(secrets)
    workdir.save_state(state)
    ui.ok(f"The system admin API can manage {label}" + (" (new token)." if changed else "."))
    return changed


def apply_email(ui: UI, target, answers: dict, secrets: dict, state: dict, workdir) -> bool:
    """Sets up (or turns off) Zitadel's mail server when the answers
    changed. A failure here doesn't undo the install: invitations stay
    links and the summary says how to finish. Returns True when the API's
    invitation mode changed (it needs a restart)."""
    action = mailserver.needs_apply(answers, secrets, state)
    if action is None:
        return False
    before = mailserver.member_invites(state)
    if action == "enable":
        ui.heading("Setting up email (Zitadel's mail server)")
    else:
        ui.heading("Turning off email")
    try:
        target.configure_email(
            mailserver.setup_args(answers) if action == "enable" else ["--disable"],
            secrets.get("smtp_password", "") if action == "enable" else "",
        )
    except (DeployError, CommandError) as exc:
        ui.warn(str(exc))
        ui.warn(
            "Email isn't set up, so member invitations come back as links. Fix the cause "
            "(for Gmail: the address and app password) and run the installer again. If "
            "Zitadel's one-time admin token has expired, run it with ZITADEL_SEED_PAT set to "
            "an instance admin's token (docs/deployment/email.md)."
        )
        return False
    mailserver.mark_applied(answers, secrets, state, action)
    workdir.save_secrets(secrets)
    workdir.save_state(state)
    if action == "enable":
        ui.ok("Zitadel sends email now; member invitations go out by email.")
    else:
        ui.ok("Email turned off; member invitations come back as links.")
    return mailserver.member_invites(state) != before


def run_render(args: argparse.Namespace) -> int:
    ui, workdir, runner, answers = setup(args)
    host = detect(runner)
    provided: dict[str, str] = {}
    try:
        questions.ask_target(ui, answers, host)
        if not answers.get("target"):
            raise MissingAnswer("target")
        questions.ask_all(ui, answers, host, provided, set(), workdir.load_secrets())
    except MissingAnswer as exc:
        ui.fail(f"Missing answer: {exc}")
        return EXIT_ANSWERS
    errors = config.validate(answers)
    if errors:
        for error in errors:
            ui.fail(error)
        return EXIT_ANSWERS
    config.save_answers(answers, workdir.answers_file)
    secrets = workdir.ensure_secrets(provided)
    if config.test_idp_enabled(answers) and testidp.ensure_secrets(secrets):
        workdir.save_secrets(secrets)
    state = workdir.first_install_state(workdir.load_state())
    workdir.save_state(state)
    images = (state.get("last_good") or {}).get("images") or {
        "api": answers["images"].get("api") or "swarmforge/api:latest",
        "worker": answers["images"].get("worker") or "swarmforge/worker:latest",
    }
    ctx = Context(
        ui=ui,
        runner=runner,
        workdir=workdir,
        answers=answers,
        secrets=secrets,
        state=state,
        host=host,
        repo=REPO,
        images=images,
    )
    target = make_target(ctx)
    if config.is_kubernetes(answers):
        from installer import render
        from installer.state import write_private

        path = target.write_values()  # type: ignore[attr-defined]
        secret = workdir.path / "kubernetes" / "secret.json"
        write_private(
            secret, render.to_json(render.kubernetes_secret(answers, secrets, target.namespace))
        )  # type: ignore[attr-defined]
        ui.ok(f"Helm values: {path}")
        ui.ok(f"Kubernetes Secret (holds secrets, mode 0600): {secret}")
        ui.info(
            "With Argo CD: keep the chart and values.json in "
            "Git; create the Secret with your secrets tool."
        )
    else:
        target.write_files()  # type: ignore[attr-defined]
        ui.ok(f"Compose env file (holds secrets, mode 0600): {target.env_path}")  # type: ignore[attr-defined]
        ui.info("Files: " + ", ".join(str(p) for p in target.files()))  # type: ignore[attr-defined]
    return EXIT_OK


def load_existing(args: argparse.Namespace):
    ui, workdir, runner, answers = setup(args)
    if not answers.get("target"):
        ui.fail(
            f"No install found in {workdir.path} (no answers.json); pass --workdir or --answers."
        )
        return None
    host = detect(runner)
    secrets = workdir.load_secrets()
    runner.add_secrets(secrets.values())
    state = workdir.load_state()
    ctx = Context(
        ui=ui,
        runner=runner,
        workdir=workdir,
        answers=answers,
        secrets=secrets,
        state=state,
        host=host,
        repo=REPO,
        images=(state.get("last_good") or {}).get("images") or {},
    )
    return ui, workdir, answers, make_target(ctx)


def run_status(args: argparse.Namespace) -> int:
    loaded = load_existing(args)
    if not loaded:
        return EXIT_ERROR
    ui, workdir, answers, target = loaded
    ui.heading(f"SwarmForge on {answers['target']}")
    target.status()
    members_line(ui, workdir.load_state())
    ca = workdir.certs / "ca.crt" if answers["tls"]["mode"] == "internal" else None
    ok, _ = health.wait_healthy(
        answers,
        target.health_address(),
        cafile=health_cafile(answers, ca),
        timeout_s=1,
        interval_s=0,
        say=ui.say,
    )
    if not ok:
        ui.warn("Some health checks failed (see above).")
    return EXIT_OK if ok else EXIT_DEPLOY


def run_uninstall(args: argparse.Namespace) -> int:
    loaded = load_existing(args)
    if not loaded:
        return EXIT_ERROR
    ui, workdir, answers, target = loaded
    what = (
        "the stack AND its data (databases, volumes)"
        if args.purge
        else "the stack (data volumes are kept)"
    )
    if not ui.confirm(f"Remove {what} from {answers['target']}?", False, assume=bool(args.yes)):
        ui.info("Nothing was changed.")
        return EXIT_OK
    target.uninstall(args.purge)
    state = workdir.load_state()
    state.pop("last_good", None)
    if args.purge:
        # A fresh database means a fresh Zitadel first start and seed.
        for key in (
            "seed",
            "seed_pat_expires",
            "created_at",
            "members",
            "email",
            "sso",
            "admin_api",
        ):
            state.pop(key, None)
        secrets = workdir.load_secrets()
        for key in (
            members.SECRET_KEY,
            "smtp_password_applied",
            *sso.SECRET_KEYS.values(),
            *adminapi.SECRET_KEYS,
        ):
            secrets.pop(key, None)
        workdir.save_secrets(secrets)
    workdir.save_state(state)
    ui.ok("Removed. The work directory (answers, secrets, CA) is kept: " + str(workdir.path))
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    command = args.command or "install"
    handlers = {
        "install": run_install,
        "render": run_render,
        "status": run_status,
        "uninstall": run_uninstall,
    }
    try:
        return handlers[command](args)
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ANSWERS


if __name__ == "__main__":
    sys.exit(main())
