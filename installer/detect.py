"""Finds out what the host already runs: Docker (and whether this node is
a Swarm manager), k3s, and any Kubernetes cluster kubectl can reach. Only
reads; changes nothing."""

from __future__ import annotations

import os
import platform
import socket
from dataclasses import dataclass, field
from pathlib import Path

from installer.runner import Runner

K3S_KUBECONFIG = "/etc/rancher/k3s/k3s.yaml"


@dataclass
class HostInfo:
    os_name: str = ""
    arch: str = ""
    is_root: bool = False
    docker: bool = False  # a working daemon, not just the CLI
    docker_cli: bool = False
    docker_version: str = ""
    compose_v2: bool = False
    swarm_manager: bool = False
    swarm_state: str = ""
    k3s: bool = False  # the k3s binary and a reachable k3s API
    k3s_kubeconfig: str = ""
    kubectl: bool = False
    kube_context: str = ""
    kube_reachable: bool = False
    kube_flavor: str = ""  # k3d | kind | k3s | "" (other)
    helm: bool = False
    openssl: bool = False
    primary_ip: str = ""
    notes: list[str] = field(default_factory=list)

    def available_targets(self) -> list[str]:
        targets = []
        if self.docker and self.compose_v2:
            targets.append("compose")
        if self.docker and self.swarm_manager:
            targets.append("swarm")
        if self.k3s:
            targets.append("k3s")
        if self.kube_reachable:
            targets.append("kubernetes")
        return targets


def primary_ip() -> str:
    """The address this host uses for outbound traffic. Opens a UDP
    socket without sending anything."""
    for probe in ("10.255.255.255", "192.0.2.1"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect((probe, 1))
                address = sock.getsockname()[0]
                if address and not address.startswith("127."):
                    return address
        except OSError:
            continue
    return "127.0.0.1"


def kube_flavor(context: str) -> str:
    if context.startswith("k3d-"):
        return "k3d"
    if context.startswith("kind-"):
        return "kind"
    return ""


def detect(runner: Runner) -> HostInfo:
    info = HostInfo(
        os_name=platform.system(),
        arch=platform.machine(),
        is_root=(hasattr(os, "geteuid") and os.geteuid() == 0),
        primary_ip=primary_ip(),
        openssl=bool(runner.which("openssl")),
        helm=bool(runner.which("helm")),
        kubectl=bool(runner.which("kubectl")),
    )

    if runner.which("docker"):
        info.docker_cli = True
        version = runner.output(
            ["docker", "version", "--format", "{{.Server.Version}}"], timeout=20
        )
        if version:
            info.docker = True
            info.docker_version = version
            info.compose_v2 = runner.ok(["docker", "compose", "version"], timeout=20)
            state = runner.output(
                [
                    "docker",
                    "info",
                    "--format",
                    "{{.Swarm.LocalNodeState}} {{.Swarm.ControlAvailable}}",
                ],
                timeout=20,
            )
            parts = state.split()
            info.swarm_state = parts[0] if parts else ""
            info.swarm_manager = len(parts) == 2 and parts[0] == "active" and parts[1] == "true"
        else:
            info.notes.append(
                "The docker command is installed but its daemon didn't answer "
                "(not running, or this user isn't allowed to use it)."
            )

    if runner.which("k3s"):
        kubeconfig = os.environ.get("KUBECONFIG") or K3S_KUBECONFIG
        if Path(kubeconfig).exists() and os.access(kubeconfig, os.R_OK):
            info.k3s_kubeconfig = kubeconfig
            info.k3s = runner.ok(
                ["k3s", "kubectl", "--kubeconfig", kubeconfig, "get", "--raw", "/readyz"],
                timeout=20,
            )
        else:
            info.notes.append(
                f"k3s is installed but {K3S_KUBECONFIG} isn't readable by this user; "
                "run the installer with sudo to use it."
            )

    if info.kubectl:
        context = runner.output(["kubectl", "config", "current-context"], timeout=10)
        if context:
            info.kube_context = context
            info.kube_flavor = kube_flavor(context)
            info.kube_reachable = runner.ok(
                ["kubectl", "--request-timeout=8s", "get", "--raw", "/readyz"], timeout=20
            )
    if info.k3s and not info.kube_flavor:
        info.kube_flavor = "k3s"
    return info
