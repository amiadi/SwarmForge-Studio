"""Installing a container runtime when the host has none: Docker Engine
or k3s, each from its project's official install script. Only with the
installer's consent (asked each time, or `allow_host_changes: true` in
the answers file), and only as root."""

from __future__ import annotations

import time
import urllib.request
from pathlib import Path

from installer import preflight
from installer.detect import HostInfo
from installer.runner import Runner
from installer.ui import UI

DOCKER_SCRIPT = "https://get.docker.com"
K3S_SCRIPT = "https://get.k3s.io"
# Used instead of k3s's own 10.42/10.43 when those clash with a route
# this host already has, so k3s never shadows an existing network.
K3S_ALT_CIDRS = ("10.142.0.0/16", "10.143.0.0/16")


class HostSetupError(Exception):
    pass


def download(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 - fixed https URLs
        dest.write_bytes(response.read())
    dest.chmod(0o700)
    return dest


def k3s_install_flags(routes_clash: list[str]) -> list[str]:
    flags = ["server", "--write-kubeconfig-mode", "0600"]
    if routes_clash:
        flags += [
            "--cluster-cidr",
            K3S_ALT_CIDRS[0],
            "--service-cidr",
            K3S_ALT_CIDRS[1],
            "--cluster-dns",
            "10.143.0.10",
        ]
    return flags


def offer_runtime(
    ui: UI, runner: Runner, answers: dict, host: HostInfo, bin_dir: Path
) -> str | None:
    """Returns "docker" or "k3s" once installed, or None if the installer
    chose not to install anything."""
    ui.heading("No container runtime found")
    for note in host.notes:
        ui.warn(note)
    if host.docker_cli and not host.docker:
        ui.info(
            "Docker is installed but not usable by this user. Start it, or add this user to the "
            "'docker' group, and run the installer again."
        )
        return None
    wanted = answers.get("target")
    default = "docker" if wanted in ("compose", "swarm") else "k3s"
    choice = ui.choose(
        "SwarmForge needs Docker or Kubernetes. Install one now?",
        [
            ("k3s", "k3s: a single-node Kubernetes (recommended; Rancher's official script)"),
            ("docker", "Docker Engine with docker compose (Docker's official script)"),
            ("none", "Nothing; I'll set one up myself"),
        ],
        default,
        key="target",
    )
    if choice == "none":
        return None
    if not host.is_root:
        raise HostSetupError("installing a runtime needs root: run the installer with sudo")
    if host.os_name != "Linux":
        raise HostSetupError("the runtime install scripts are for Linux only")

    if choice == "docker":
        what = (
            "This installs Docker Engine system-wide from https://get.docker.com, adds Docker's "
            "package repository, and starts the docker service. Docker creates its own bridge "
            "network (docker0) and firewall rules for containers."
        )
    else:
        clash = preflight.k3s_cidr_clashes()
        if clash:
            ui.warn(
                "k3s's default address ranges clash with "
                f"routes this host has ({', '.join(clash)}); "
                f"k3s will use {K3S_ALT_CIDRS[0]} and {K3S_ALT_CIDRS[1]} instead."
            )
        what = (
            "This installs k3s system-wide from https://get.k3s.io and starts the k3s service. "
            "k3s adds its own pod network, firewall rules, and Traefik on ports 80 and 443."
        )
        used = [p for p in (80, 443) if preflight.port_in_use(p, "tcp")]
        if used:
            raise HostSetupError(
                f"port(s) {', '.join(map(str, used))} are in use; k3s's ingress needs 80 and 443. "
                "Free them, or install Docker instead and use other ports."
            )
    ui.info(what)
    if not ui.confirm(
        "Make this change to the host?", False, assume=bool(answers.get("allow_host_changes"))
    ):
        return None

    if choice == "docker":
        script = download(DOCKER_SCRIPT, bin_dir / "get-docker.sh")
        runner.run(["sh", str(script)], timeout=1800, capture=False)
        runner.run(["systemctl", "enable", "--now", "docker"], check=False)
        answers["target"] = (
            answers.get("target") if answers.get("target") in ("compose",) else "compose"
        )
    else:
        script = download(K3S_SCRIPT, bin_dir / "get-k3s.sh")
        flags = " ".join(k3s_install_flags(preflight.k3s_cidr_clashes()))
        runner.run(
            ["sh", str(script)], env={"INSTALL_K3S_EXEC": flags}, timeout=1800, capture=False
        )
        for _ in range(60):
            if runner.ok(["k3s", "kubectl", "get", "--raw", "/readyz"]):
                break
            time.sleep(5)
        else:
            raise HostSetupError(
                "k3s was installed but didn't become ready; see `journalctl -u k3s`"
            )
        answers["target"] = "k3s"
    return choice
