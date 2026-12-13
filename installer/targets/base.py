"""What every deployment target shares: the context it works in, building
the SwarmForge images, and the TLS files."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from installer import tls
from installer.detect import HostInfo
from installer.runner import Runner
from installer.state import Workdir
from installer.ui import UI


class DeployError(Exception):
    """The deployment failed; the message says what to look at."""


@dataclass
class Context:
    ui: UI
    runner: Runner
    workdir: Workdir
    answers: dict
    secrets: dict
    state: dict
    host: HostInfo
    repo: Path
    images: dict = field(default_factory=dict)


def parse_seed_output(output: str) -> dict:
    """The seed script's --json result is the last JSON line it prints."""
    for line in reversed(output.strip().splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            data = json.loads(line)
            if "org_id" in data:
                return data
    raise DeployError("the seed step didn't print a result; see install.log")


def seed_args(answers: dict) -> list[str]:
    args = ["--json"]
    admin = answers.get("admin") or {}
    if admin.get("email"):
        args += ["--user-email", admin["email"]]
    if admin.get("username"):
        args += ["--username", admin["username"]]
    return args


SEED_SHELL = (
    # The token comes in on stdin, so it never appears on a command line.
    "IFS= read -r ZITADEL_SEED_PAT; export ZITADEL_SEED_PAT; "
    'exec python -m deploy.seed_admin_org "$@"'
)


class Target:
    name = "base"

    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self.ui = ctx.ui
        self.run = ctx.runner
        self.answers = ctx.answers

    # -- images ------------------------------------------------------------
    def build_images(self) -> dict:
        """Builds the api and worker images from this checkout and tags
        them by content, so a changed build always gets a new tag (and an
        unchanged one keeps its tag, so nothing restarts for nothing)."""
        images = {}
        for role in ("api", "worker"):
            self.ui.info(f"Building the {role} image (the first build takes a few minutes)...")
            temp = f"swarmforge/{role}:installer-build"
            self.run.run(
                ["docker", "build", "--target", role, "-t", temp, str(self.ctx.repo)],
                timeout=3600,
            )
            image_id = self.run.output(["docker", "image", "inspect", "--format", "{{.Id}}", temp])
            digest = image_id.split(":", 1)[-1][:12] or "local"
            final = f"swarmforge/{role}:{digest}"
            self.run.run(["docker", "tag", temp, final])
            images[role] = final
        return images

    def resolve_images(self) -> dict:
        source = self.answers["images"]["source"]
        if source == "registry":
            return {
                "api": self.answers["images"]["api"],
                "worker": self.answers["images"]["worker"],
            }
        return self.build_images()

    # -- TLS -----------------------------------------------------------------
    def prepare_tls(self) -> Path | None:
        """Writes certs/tls.crt + tls.key (not for Let's Encrypt). Returns
        the CA file clients must trust, if it's the system's own CA."""
        mode = self.answers["tls"]["mode"]
        certs = self.ctx.workdir.certs
        certs.mkdir(parents=True, exist_ok=True)
        hosts = [self.answers["dns"]["api_host"], self.answers["dns"]["auth_host"]]
        if mode == "internal":
            if self.run.dry_run:
                return certs / "ca.crt"
            tls.issue_from_internal_ca(self.run, certs, hosts)
            tls.make_readable_for_proxy(certs)
            return certs / "ca.crt"
        if mode == "existing":
            crt, key = tls.install_provided(
                self.run, certs, self.answers["tls"]["cert_file"], self.answers["tls"]["key_file"]
            )
            problems = tls.certificate_problems(self.run, crt, key, hosts)
            if problems:
                raise DeployError("the certificate can't be used: " + "; ".join(problems))
            tls.make_readable_for_proxy(certs)
        return None

    # -- interface -------------------------------------------------------------
    def our_ports(self) -> set[int]:
        return set()

    def deploy(self) -> None:
        raise NotImplementedError

    def health_address(self) -> str:
        return self.answers["host_ip"]

    def seed(self) -> dict:
        raise NotImplementedError

    def diagnostics(self) -> str:
        return ""

    def rollback(self, previous: dict | None) -> None:
        raise NotImplementedError

    def status(self) -> None:
        raise NotImplementedError

    def uninstall(self, purge: bool) -> None:
        raise NotImplementedError

    def snapshot(self) -> dict:
        """What's needed to go back to this deployment later."""
        return {"images": dict(self.ctx.images)}
