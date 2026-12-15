"""The installer's work directory: secrets, state, rendered files, log.

Layout (default ~/.swarmforge, or --workdir):

  answers.json    the answers used (no secrets) — re-run with --answers
  secrets.json    generated and provided secrets, mode 0600 — back it up
  state.json      what's been done: first-install time, seed result,
                  the last configuration that came up healthy (rollback)
  install.log     every command run, secrets redacted
  certs/          TLS certificate and key; ca.crt for the system's own CA
  compose/, dns/  files the Docker targets mount
  kubernetes/     Helm values written for the Kubernetes targets
"""

from __future__ import annotations

import base64
import json
import os
import secrets as pysecrets
import time
from pathlib import Path
from typing import Any

SECRET_NAMES = (
    "db_password",
    "zitadel_masterkey",
    "zitadel_admin_password",
    "login_cookie_secret",
    "swarmforge_secrets_keys",
    "grafana_admin_password",
)


def default_workdir() -> Path:
    return Path(os.environ.get("SWARMFORGE_WORKDIR") or Path.home() / ".swarmforge")


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, 0o600)


def write_private(path: Path, text: str) -> None:
    _write_private(path, text)


def generate_password(length: int = 32) -> str:
    """URL-safe and shell/env-file safe: letters and digits only."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
    return "".join(pysecrets.choice(alphabet) for _ in range(length))


def generate_fernet_key() -> str:
    """Same format as cryptography's Fernet.generate_key()."""
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


class Workdir:
    def __init__(self, path: Path) -> None:
        self.path = Path(path).expanduser().resolve()

    # paths
    @property
    def answers_file(self) -> Path:
        return self.path / "answers.json"

    @property
    def secrets_file(self) -> Path:
        return self.path / "secrets.json"

    @property
    def state_file(self) -> Path:
        return self.path / "state.json"

    @property
    def log_file(self) -> Path:
        return self.path / "install.log"

    @property
    def certs(self) -> Path:
        return self.path / "certs"

    def ensure(self) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        os.chmod(self.path, 0o700)

    # secrets
    def load_secrets(self) -> dict[str, str]:
        if self.secrets_file.exists():
            return json.loads(self.secrets_file.read_text(encoding="utf-8"))
        return {}

    def ensure_secrets(self, provided: dict[str, str] | None = None) -> dict[str, str]:
        """Loads the kept secrets, generates any missing ones and saves.
        A re-run reuses them, so nothing changes under a running stack."""
        current = self.load_secrets()
        for key, value in (provided or {}).items():
            if value:
                current[key] = value
        generators = {
            "db_password": generate_password,
            "zitadel_masterkey": lambda: generate_password(32),
            # Zitadel's default password policy wants upper, lower, digit, symbol.
            "zitadel_admin_password": lambda: generate_password(20) + "!1aA",
            "login_cookie_secret": lambda: generate_password(48),
            "swarmforge_secrets_keys": generate_fernet_key,
            "grafana_admin_password": lambda: generate_password(24),
        }
        for name in SECRET_NAMES:
            if not current.get(name):
                current[name] = generators[name]()
        self.save_secrets(current)
        return current

    def save_secrets(self, secrets: dict[str, str]) -> None:
        _write_private(self.secrets_file, json.dumps(secrets, indent=2, sort_keys=True) + "\n")

    # state
    def load_state(self) -> dict[str, Any]:
        if self.state_file.exists():
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        return {}

    def save_state(self, state: dict[str, Any]) -> None:
        _write_private(self.state_file, json.dumps(state, indent=2, sort_keys=True) + "\n")

    def first_install_state(self, state: dict[str, Any]) -> dict[str, Any]:
        """Values fixed at the first install and reused afterwards."""
        if "created_at" not in state:
            state["created_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        if "seed_pat_expires" not in state:
            # The instance-owner token Zitadel writes on its first start is
            # only needed for the seed step right after it: one day.
            state["seed_pat_expires"] = time.strftime(
                "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 24 * 3600)
            )
        return state
