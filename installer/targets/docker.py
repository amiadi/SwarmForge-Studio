"""Plain Docker (docker compose) and Docker Swarm (docker stack deploy).
Both use deploy/compose/docker-compose.prod.yml and the same settings."""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

from installer import adminapi, config, members, render, sso, testidp
from installer.mailserver import EMAIL_SHELL
from installer.members import MEMBERS_SHELL
from installer.runner import CommandError
from installer.sso import SSO_SHELL
from installer.state import write_private
from installer.targets.base import SEED_SHELL, DeployError, Target, parse_seed_output, seed_args

PROJECT = "swarmforge"
NETWORK = f"{PROJECT}_internal"
BOOTSTRAP_VOLUME = f"{PROJECT}_zitadel-bootstrap"


class DockerTarget(Target):
    """Shared by compose and swarm."""

    swarm = False
    # Set by write_files(): the DNS server's files changed on this run.
    dns_changed = False

    @property
    def env_path(self) -> Path:
        return self.ctx.workdir.path / "swarmforge.env"

    def env(self) -> dict[str, str]:
        return render.compose_env(
            self.answers, self.ctx.secrets, self.ctx.state, self.ctx.workdir.path, self.ctx.images
        )

    def files(self) -> list[Path]:
        return render.compose_files(
            self.answers, self.ctx.repo, self.ctx.secrets, self.ctx.state
        )

    def file_args(self) -> list[str]:
        args: list[str] = []
        flag = "-c" if self.swarm else "-f"
        for path in self.files():
            args += [flag, str(path)]
        return args

    def write_files(self) -> None:
        wd = self.ctx.workdir.path
        compose_dir = wd / "compose"
        compose_dir.mkdir(parents=True, exist_ok=True)
        src = self.ctx.repo / "deploy" / "compose"
        files = self.ctx.repo / "deploy" / "helm" / "swarmforge" / "files"
        shutil.copyfile(src / "db-init.sh", compose_dir / "db-init.sh")
        for name in ("temporal-schema.sh", "temporal-namespace.sh"):
            shutil.copyfile(files / name, compose_dir / name)
        caddyfile = (src / "Caddyfile").read_text()
        if config.observability_enabled(self.answers):
            caddyfile += (src / "Caddyfile.grafana").read_text()
            self.write_observability(files / "observability")
        tools = sso.ready(self.answers, self.ctx.secrets, self.ctx.state)
        if "temporal" in tools:
            caddyfile += (src / "Caddyfile.temporal").read_text()
        if config.test_idp_enabled(self.answers):
            caddyfile += (src / "Caddyfile.test-idp").read_text()
            self.write_test_idp()
        (compose_dir / "Caddyfile").write_text(caddyfile)
        gateway = compose_dir / "Caddyfile.sso-gateway"
        if tools:
            shutil.copyfile(src / "Caddyfile.sso-gateway", gateway)
        elif gateway.exists():
            gateway.unlink()
        for path in compose_dir.iterdir():
            if path.name != "stack.json":
                path.chmod(0o644)
        compose_dir.chmod(0o755)
        if self.answers["dns"]["mode"] == "internal":
            dns_dir = wd / "dns"
            dns_dir.mkdir(parents=True, exist_ok=True)
            core_path, zone_path = dns_dir / "Corefile", dns_dir / "zone.db"
            old_core = core_path.read_text() if core_path.exists() else None
            old_zone = zone_path.read_text() if zone_path.exists() else None
            core = render.corefile(self.answers)
            zone = render.next_zone_file(self.answers, old_zone)
            core_path.write_text(core)
            zone_path.write_text(zone)
            for path in (dns_dir, core_path, zone_path):
                path.chmod(0o755 if path.is_dir() else 0o644)
            # The DNS server reads both files from a mounted directory, so
            # `up` doesn't restart it when they change; restart it after the
            # deploy, so a new name (keycloak.<domain>, grafana.<domain>)
            # answers at once, not only after CoreDNS's next reload.
            self.dns_changed = old_core is not None and (old_core, old_zone) != (core, zone)
        self.write_members_token()
        self.write_admin_api_tokens()
        write_private(self.env_path, render.env_file_text(self.env()))

    def restart_dns(self) -> None:
        """Restarts the DNS server after its files changed (write_files)."""
        if not self.dns_changed or self.answers["dns"]["mode"] != "internal":
            return
        self.ui.info("Restarting the DNS server for the new names...")
        if self.swarm:
            args = ["docker", "service", "update", "--force", "--quiet", f"{PROJECT}_dns"]
            ok = self.run.run(args, check=False, timeout=300).returncode == 0
        else:
            ok = self.compose("restart", "dns", check=False, timeout=300).returncode == 0
        if ok:
            self.dns_changed = False
        else:
            self.ui.warn(
                "The DNS server couldn't be restarted; it picks up the new names "
                "within a minute by itself."
            )

    def write_test_idp(self) -> None:
        """The test identity providers' files (installer/testidp.py):
        Keycloak's realm to import, and the CA Zitadel trusts to reach
        Keycloak over HTTPS through the proxy. Both directories are
        mounted read-only; the files must be readable by the containers'
        own users, the work directory around them stays private (0700)."""
        base = self.ctx.workdir.path / "test-idp"
        realm_dir, ca_dir = base / "keycloak", base / "ca"
        for directory in (base, realm_dir, ca_dir):
            directory.mkdir(parents=True, exist_ok=True)
            directory.chmod(0o755)
        realm = realm_dir / f"realm-{testidp.KEYCLOAK_REALM}.json"
        write_private(realm, testidp.realm_json(self.answers, self.ctx.secrets))
        realm.chmod(0o644)
        ca = ca_dir / "ca.crt"
        tls = self.answers["tls"]
        source = None
        if tls["mode"] == "internal":
            source = self.ctx.workdir.certs / "ca.crt"
        elif tls["mode"] == "existing" and tls.get("ca_file"):
            source = Path(tls["ca_file"])
        if source and source.exists():
            shutil.copyfile(source, ca)
            ca.chmod(0o644)
        elif ca.exists():
            ca.unlink()

    def write_members_token(self) -> None:
        """The member-management token (installer/members.py), in a
        directory mounted read-only into the api container, which reads
        it on every call. The file must be readable by the container's
        own user; the work directory around it stays private (0700)."""
        directory = self.ctx.workdir.path / "zitadel-members"
        directory.mkdir(parents=True, exist_ok=True)
        directory.chmod(0o755)
        path = directory / members.FILE_NAME
        token = self.ctx.secrets.get(members.SECRET_KEY, "")
        if not token:
            if path.exists():
                path.unlink()
            return
        if path.exists() and path.read_text(encoding="utf-8").strip() == token:
            return
        tmp = directory / (members.FILE_NAME + ".tmp")
        write_private(tmp, token + "\n")
        tmp.chmod(0o644)
        tmp.replace(path)

    def write_admin_api_tokens(self) -> None:
        """The system admin API's Zitadel and Grafana tokens
        (installer/adminapi.py), like the member-management token: a
        directory mounted read-only into the api container."""
        directory = self.ctx.workdir.path / adminapi.DIRECTORY
        directory.mkdir(parents=True, exist_ok=True)
        directory.chmod(0o755)
        for name, key in (
            (adminapi.ZITADEL_FILE, adminapi.ZITADEL_SECRET_KEY),
            (adminapi.GRAFANA_FILE, adminapi.GRAFANA_SECRET_KEY),
        ):
            path = directory / name
            token = self.ctx.secrets.get(key, "")
            if not token:
                if path.exists():
                    path.unlink()
                continue
            if path.exists() and path.read_text(encoding="utf-8").strip() == token:
                continue
            tmp = directory / (name + ".tmp")
            write_private(tmp, token + "\n")
            tmp.chmod(0o644)
            tmp.replace(path)

    def write_observability(self, src: Path) -> None:
        """Prometheus, Loki, Tempo and Grafana settings, readable by their
        containers (none of them holds a secret)."""
        out = self.ctx.workdir.path / "observability"
        provisioning = out / "grafana" / "provisioning"
        dashboards = out / "grafana" / "dashboards"
        for directory in (
            out,
            out / "grafana",
            provisioning,
            provisioning / "datasources",
            provisioning / "dashboards",
            provisioning / "alerting",
            provisioning / "plugins",
            dashboards,
        ):
            directory.mkdir(parents=True, exist_ok=True)
            directory.chmod(0o755)
        target = "swarm" if self.swarm else "compose"
        written = {
            out / "prometheus.yml": render.prometheus_config(
                (src / "prometheus.yml").read_text(), target
            ),
            out / "loki.yml": (src / "loki.yml").read_text(),
            out / "tempo.yml": (src / "tempo.yml").read_text(),
            provisioning / "datasources" / "swarmforge.yml": (
                src / "grafana-datasources.yml"
            ).read_text(),
            provisioning / "dashboards" / "swarmforge.yml": (
                src / "grafana-dashboards.yml"
            ).read_text(),
            provisioning / "alerting" / "swarmforge.yml": (src / "grafana-alerts.yml").read_text(),
        }
        for path in dashboards.glob("*.json"):
            path.unlink()
        for path in sorted((src / "dashboards").glob("*.json")):
            written[dashboards / path.name] = path.read_text()
        for path, text in written.items():
            path.write_text(text)
            path.chmod(0o644)

    def our_ports(self) -> set[int]:
        return published_ports(self.run)

    # -- seed --------------------------------------------------------------
    def read_admin_pat(self) -> str:
        postgres_image = "postgres:15.20"
        for _ in range(30):
            result = self.run.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "-v",
                    f"{BOOTSTRAP_VOLUME}:/b:ro",
                    "--entrypoint",
                    "cat",
                    postgres_image,
                    "/b/admin.pat",
                ],
                check=False,
                mutating=False,
                merge_stderr=False,
            )
            token = (result.stdout or "").strip()
            if result.returncode == 0 and token:
                self.run.add_secrets([token])
                return token
            time.sleep(5)
        raise DeployError(
            "Zitadel's one-time admin token isn't there. It's written only on Zitadel's very "
            "first start; if this database was set up before, run deploy/seed_admin_org.py by "
            "hand (see its instructions)."
        )

    def seed(self) -> dict:
        token = self.read_admin_pat()
        args = [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network",
            NETWORK,
            "-e",
            "ZITADEL_SEED_ISSUER=http://zitadel:8080",
            "-e",
            f"ZITADEL_SEED_HOST={self.answers['dns']['auth_host']}",
            "--entrypoint",
            "sh",
            self.ctx.images["api"],
            "-c",
            SEED_SHELL,
            "seed",
            *seed_args(self.answers),
        ]
        result = self.run.run(args, input_text=token + "\n", check=False, log_output=False)
        if result.returncode != 0:
            raise DeployError(
                "the seed step failed:\n" + self.run.redact(result.stdout or "")[-2000:]
            )
        return parse_seed_output(result.stdout)

    def configure_email(self, args: list[str], password: str) -> None:
        token = self.admin_token()
        result = self.run.run(
            [
                "docker",
                "run",
                "--rm",
                "-i",
                "--network",
                NETWORK,
                "-e",
                "ZITADEL_SEED_ISSUER=http://zitadel:8080",
                "-e",
                f"ZITADEL_SEED_HOST={self.answers['dns']['auth_host']}",
                "--entrypoint",
                "sh",
                self.ctx.images["api"],
                "-c",
                EMAIL_SHELL,
                "smtp",
                *args,
            ],
            input_text=token + "\n" + password + "\n",
            check=False,
            log_output=False,
        )
        self.ui.say(self.run.redact(result.stdout or "").rstrip())
        if result.returncode != 0:
            raise DeployError("the email setup step failed (see above)")

    def run_members_setup(self, args: list[str], input_text: str):
        return self._run_in_api(MEMBERS_SHELL, "members", args, input_text)

    def run_admin_api_setup(self, kind: str, args: list[str], input_text: str):
        return self._run_in_api(adminapi.shell(kind), "admin-api", args, input_text)

    def run_sso_setup(self, args: list[str], input_text: str):
        return self._run_in_api(SSO_SHELL, "sso", args, input_text)

    def _run_in_api(self, shell: str, name: str, args: list[str], input_text: str):
        return self.run.run(
            [
                "docker",
                "run",
                "--rm",
                "-i",
                "--network",
                NETWORK,
                "-e",
                "ZITADEL_SEED_ISSUER=http://zitadel:8080",
                "-e",
                f"ZITADEL_SEED_HOST={self.answers['dns']['auth_host']}",
                "--entrypoint",
                "sh",
                self.ctx.images["api"],
                "-c",
                shell,
                name,
                *args,
            ],
            input_text=input_text,
            check=False,
            merge_stderr=False,
            log_output=False,
            timeout=300,
        )

    # -- rollback ----------------------------------------------------------
    def snapshot(self) -> dict:
        return {"images": dict(self.ctx.images), "env": self.env_path.read_text()}

    def restore_env(self, previous: dict) -> None:
        write_private(self.env_path, previous["env"])
        self.ctx.images = dict(previous["images"])


class ComposeTarget(DockerTarget):
    name = "compose"

    def compose(self, *args: str, **kwargs):
        return self.run.run(
            [
                "docker",
                "compose",
                "-p",
                PROJECT,
                "--env-file",
                str(self.env_path),
                *self.file_args(),
                *args,
            ],
            **kwargs,
        )

    def deploy(self) -> None:
        self.write_files()
        self.ui.info("Starting the stack (Zitadel's first start takes a few minutes)...")
        try:
            self.compose("up", "-d", "--remove-orphans", timeout=2400)
        except CommandError as exc:
            raise DeployError(str(exc)) from exc
        self.restart_dns()

    def diagnostics(self) -> str:
        ps = self.compose("ps", "-a", check=False, mutating=False).stdout or ""
        logs = self.compose("logs", "--tail", "40", check=False, mutating=False).stdout or ""
        return ps + "\n" + logs[-6000:]

    def rollback(self, previous: dict | None) -> None:
        if previous:
            self.ui.info("Going back to the last configuration that worked...")
            self.restore_env(previous)
            self.compose("up", "-d", "--remove-orphans", check=False, timeout=2400)
        else:
            self.ui.info("Stopping what this first install started (your data volumes are kept)...")
            self.compose("down", "--remove-orphans", check=False, timeout=600)

    def status(self) -> None:
        self.ui.say(self.compose("ps", "-a", check=False, mutating=False).stdout or "")

    def uninstall(self, purge: bool) -> None:
        args = ["down", "--remove-orphans"] + (["--volumes"] if purge else [])
        self.compose(*args, check=False, timeout=600, capture=False)


class SwarmTarget(DockerTarget):
    name = "swarm"
    swarm = True

    @property
    def stack_path(self) -> Path:
        return self.ctx.workdir.path / "compose" / "stack.json"

    def render_stack(self) -> Path:
        """The same compose files, resolved by `docker compose config` and
        trimmed to what `docker stack deploy` accepts. Holds secrets: 0600."""
        result = self.run.run(
            [
                "docker",
                "compose",
                "-p",
                PROJECT,
                "--env-file",
                str(self.env_path),
                *[a for f in self.files() for a in ("-f", str(f))],
                "config",
                "--format",
                "json",
            ],
            mutating=False,
            merge_stderr=False,
            log_output=False,
        )
        stack = swarm_stack(json.loads(result.stdout or "{}"))
        write_private(self.stack_path, json.dumps(stack, indent=2, sort_keys=True) + "\n")
        return self.stack_path

    def stack_deploy(self) -> None:
        args = [
            "docker",
            "stack",
            "deploy",
            "--prune",
            "--with-registry-auth",
            "--detach=true",
            "-c",
            str(self.render_stack()),
            PROJECT,
        ]
        for attempt in range(6):
            try:
                self.run.run(args, timeout=600)
                return
            except CommandError as exc:
                # Swarm refuses to update a service whose previous update is
                # still being applied; waiting and trying again is the fix.
                if "update out of sequence" not in exc.output or attempt == 5:
                    raise
                time.sleep(10)

    def deploy(self) -> None:
        self.write_files()
        self.ui.info("Deploying the stack to Swarm...")
        try:
            self.stack_deploy()
        except CommandError as exc:
            raise DeployError(str(exc)) from exc
        self.restart_dns()
        self.wait_for_updates()

    def updating_services(self) -> list[str]:
        """Services whose rolling update Swarm is still applying."""
        ids = self.run.output(
            ["docker", "service", "ls", "-q", "--filter", f"label={STACK_LABEL}={PROJECT}"]
        ).split()
        if not ids:
            return []
        lines = self.run.output(
            [
                "docker",
                "service",
                "inspect",
                "--format",
                "{{.Spec.Name}} {{if .UpdateStatus}}{{.UpdateStatus.State}}{{end}}",
                *ids,
            ]
        ).splitlines()
        busy = []
        for line in lines:
            name, _, state = line.partition(" ")
            if state.strip() in UPDATING_STATES:
                busy.append(name)
        return busy

    def wait_for_updates(self, timeout: float = 600, interval: float = 5) -> None:
        """`docker stack deploy --detach=true` returns before Swarm has replaced
        the running tasks, so the old ones (with the old settings) keep
        answering for a while. Health checks and the setup steps that follow
        must see the new ones, so wait until no service is mid-update."""
        if self.run.dry_run:
            return
        deadline = time.monotonic() + timeout
        busy = self.updating_services()
        while busy:
            if time.monotonic() >= deadline:
                self.ui.warn(
                    "Swarm is still updating "
                    + ", ".join(sorted(busy))
                    + "; carrying on, the health check will tell."
                )
                return
            time.sleep(interval)
            busy = self.updating_services()

    def diagnostics(self) -> str:
        services = self.run.output(["docker", "stack", "services", PROJECT])
        tasks = self.run.output(["docker", "stack", "ps", "--no-trunc", PROJECT])
        return services + "\n" + tasks[-6000:]

    def rollback(self, previous: dict | None) -> None:
        if previous:
            self.ui.info("Going back to the last configuration that worked...")
            self.restore_env(previous)
            try:
                self.stack_deploy()
            except CommandError as exc:
                self.ui.warn(f"Going back didn't work either: {exc}")
        else:
            self.ui.info("Removing what this first install started (your data volumes are kept)...")
            self.run.run(["docker", "stack", "rm", PROJECT], check=False, timeout=600)

    def status(self) -> None:
        self.ui.say(self.run.output(["docker", "stack", "services", PROJECT]))

    def uninstall(self, purge: bool) -> None:
        self.run.run(["docker", "stack", "rm", PROJECT], check=False, timeout=600, capture=False)
        if purge:
            time.sleep(15)
            names = self.run.output(
                ["docker", "volume", "ls", "-q", "--filter", f"name={PROJECT}_"]
            )
            for volume in names.split():
                self.run.run(["docker", "volume", "rm", volume], check=False)


STACK_LABEL = "com.docker.stack.namespace"
UPDATING_STATES = ("updating", "rollback_started")
ONE_SHOT = ("db-init", "migrate", "temporal-schema", "temporal-namespace")
SWARM_UNSUPPORTED = ("depends_on", "restart", "security_opt", "container_name", "pull_policy")


def swarm_stack(resolved: dict) -> dict:
    """Turns `docker compose config --format json` output into a file
    `docker stack deploy` takes."""
    stack: dict = {
        "services": {},
        "networks": resolved.get("networks", {}),
        "volumes": resolved.get("volumes", {}),
    }
    for name, service in resolved.get("services", {}).items():
        service = {k: v for k, v in service.items() if k not in SWARM_UNSUPPORTED and v is not None}
        for port in service.get("ports", []):
            if isinstance(port, dict) and isinstance(port.get("published"), str):
                port["published"] = int(port["published"])
        for volume in service.get("volumes", []):
            if isinstance(volume, dict):
                volume.pop("bind", None)  # create_host_path: compose only
        if name in ONE_SHOT:
            service.setdefault("deploy", {})["restart_policy"] = {
                "condition": "on-failure",
                "delay": "5s",
                "max_attempts": 30,
            }
        stack["services"][name] = service
    return stack


def published_ports(runner) -> set[int]:
    """Host ports SwarmForge's own containers already publish (a re-run
    finds 80/443 "in use" by its own proxy, which is fine)."""
    ports: set[int] = set()
    listings = [
        runner.output(
            [
                "docker",
                "ps",
                "--filter",
                f"label=com.docker.compose.project={PROJECT}",
                "--format",
                "{{.Ports}}",
            ]
        ),
        runner.output(
            [
                "docker",
                "ps",
                "--filter",
                f"label=com.docker.stack.namespace={PROJECT}",
                "--format",
                "{{.Ports}}",
            ]
        ),
        runner.output(
            [
                "docker",
                "service",
                "ls",
                "--filter",
                f"label=com.docker.stack.namespace={PROJECT}",
                "--format",
                "{{.Ports}}",
            ]
        ),
    ]
    for listing in listings:
        for line in listing.splitlines():
            for part in line.split(","):
                part = part.strip()
                if "->" in part:
                    published = part.split("->")[0].rsplit(":", 1)[-1]
                    if published.isdigit():
                        ports.add(int(published))
    return ports


def compose_ps_json(text: str) -> list[dict]:
    """`docker compose ps --format json` prints one object per line
    (newer) or one array (older)."""
    text = text.strip()
    if not text:
        return []
    if text.startswith("["):
        return json.loads(text)
    return [json.loads(line) for line in text.splitlines() if line.strip()]
