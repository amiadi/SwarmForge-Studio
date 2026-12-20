"""What every deployment target shares: the context it works in, building
the SwarmForge images, and the TLS files."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from installer import adminapi, config, members, tls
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


# What the Dockerfile copies (keep in step with it and .dockerignore).
IMAGE_SOURCES = (
    "Dockerfile",
    "pyproject.toml",
    "alembic.ini",
    "app",
    "migrations",
    "deploy",
    "web",
)
IMAGE_EXCLUDE = (
    "deploy/helm",
    "web/node_modules",
    "web/dist",
    "web/test-results",
    "web/playwright-report",
)


def source_hash(repo: Path) -> str:
    """A short hash of every file the images are built from."""
    digest = hashlib.sha256()
    files: list[Path] = []
    for name in IMAGE_SOURCES:
        path = repo / name
        if path.is_file():
            files.append(path)
        elif path.is_dir():
            files.extend(p for p in path.rglob("*") if p.is_file())
    for path in sorted(files):
        rel = path.relative_to(repo).as_posix()
        if "__pycache__" in rel or rel.startswith(IMAGE_EXCLUDE) or rel.endswith(".pyc"):
            continue
        digest.update(rel.encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()[:12]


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
        """Builds the api and worker images from this checkout, tagged by a
        hash of the files that go into them. A re-run with the same source
        finds the images already there and builds nothing, so the stack
        doesn't restart for nothing."""
        tag = source_hash(self.ctx.repo)
        images = {}
        for role in ("api", "worker"):
            image = f"swarmforge/{role}:{tag}"
            if not self.run.dry_run and self.run.ok(["docker", "image", "inspect", image]):
                self.ui.info(f"The {role} image for this source is already built ({image}).")
            else:
                self.ui.info(f"Building the {role} image (the first build takes a few minutes)...")
                self.run.run(
                    ["docker", "build", "--target", role, "-t", image, str(self.ctx.repo)],
                    timeout=3600,
                )
            images[role] = image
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
        hosts = config.public_hosts(self.answers)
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

    def admin_token(self) -> str:
        """An instance admin's token for Zitadel's admin API, the first of:
        ZITADEL_SEED_PAT; the one Zitadel wrote on its first start, while
        it's valid (a day); the system admin API account's own token
        (IAM_OWNER, kept in secrets.json). Raises DeployError, saying how
        to go on, when there's none."""
        token = self.optional_admin_token()
        if token:
            return token
        raise DeployError(
            "no instance admin token for Zitadel: its one-time token has expired and the "
            "system admin API's account (swarmforge-admin-api) has no valid token in "
            "secrets.json yet. Run the installer again with ZITADEL_SEED_PAT set to an "
            "instance admin's token (scripts/get_admin_token.sh prints one)."
        )

    def read_admin_pat(self) -> str:
        raise NotImplementedError

    def optional_admin_token(self) -> str:
        """An instance admin token when one is at hand without asking:
        ZITADEL_SEED_PAT, Zitadel's one-time token while it's valid, or
        the system admin API account's own token. Empty otherwise (the
        member-management step can then still renew its token with the
        token itself)."""
        token = os.environ.get("ZITADEL_SEED_PAT", "").strip()
        if token:
            self.run.add_secrets([token])
            return token
        if members.admin_token_usable(self.ctx.state):
            try:
                return self.read_admin_pat()
            except DeployError:
                pass
        token = adminapi.stored_zitadel_token(self.ctx.secrets, self.ctx.state)
        if token:
            self.run.add_secrets([token])
        return token

    def run_members_setup(self, args: list[str], input_text: str):
        """Runs deploy/ensure_members_account.py in the api image (see
        installer/members.py); returns the finished process, stdout
        holding its JSON result and stderr its progress."""
        raise NotImplementedError

    def run_admin_api_setup(self, kind: str, args: list[str], input_text: str):
        """Runs the admin API's account setup for `kind` ("zitadel" or
        "grafana", installer/adminapi.py) in the api image; returns the
        finished process, stdout holding its JSON result."""
        raise NotImplementedError

    def run_sso_setup(self, args: list[str], input_text: str):
        """Runs deploy/ensure_system_access.py in the api image (see
        installer/sso.py); returns the finished process, stdout holding
        its JSON result and stderr its progress."""
        raise NotImplementedError

    def configure_email(self, args: list[str], password: str) -> None:
        """Runs deploy/ensure_smtp.py in the api image (see
        installer/mailserver.py)."""
        raise NotImplementedError

    def diagnostics(self) -> str:
        return ""

    def rollback(self, previous: dict | None) -> None:
        raise NotImplementedError

    def status(self) -> None:
        raise NotImplementedError

    def uninstall(self, purge: bool) -> None:
        raise NotImplementedError

    def dns_address(self) -> str | None:
        """Where the system's own DNS server answers, when the target
        decides it (Kubernetes: the Service's cluster IP). None: the
        address in the answers."""
        return None

    def snapshot(self) -> dict:
        """What's needed to go back to this deployment later."""
        return {"images": dict(self.ctx.images)}
