"""Checks before anything is changed: OS, CPU, memory, disk, free ports,
internet access, address ranges that would clash with the host's own
networks, and the tools each choice needs. A failed check stops the
installer with an explanation; a warning lets it go on."""

from __future__ import annotations

import ipaddress
import os
import shutil
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from installer.config import dns_on_lan, dns_port, is_kubernetes, observability_enabled
from installer.detect import HostInfo

MIN_RAM_GB = 4.0
HARD_MIN_RAM_GB = 2.5
MIN_DISK_GB = 20.0
HARD_MIN_DISK_GB = 8.0
REGISTRIES = ("https://registry-1.docker.io/v2/", "https://ghcr.io/v2/")
# k3s's own defaults for pod and service addresses.
K3S_CIDRS = ("10.42.0.0/16", "10.43.0.0/16")


@dataclass
class Check:
    name: str
    status: str  # ok | warn | fail
    message: str


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)

    def add(self, name: str, status: str, message: str) -> None:
        self.checks.append(Check(name, status, message))

    @property
    def failed(self) -> list[Check]:
        return [c for c in self.checks if c.status == "fail"]


# -- host facts (small, separately testable functions) -----------------
def memory_gb(meminfo: Path = Path("/proc/meminfo")) -> float | None:
    try:
        for line in meminfo.read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) / (1024 * 1024)
    except OSError:
        pass
    return None


def disk_free_gb(path: Path) -> float:
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return shutil.disk_usage(str(probe)).free / (1024**3)


def _hex_port(addr: str) -> int:
    return int(addr.rsplit(":", 1)[1], 16)


def _hex_ip(addr: str) -> str:
    raw = addr.rsplit(":", 1)[0]
    if len(raw) == 8:
        return str(ipaddress.IPv4Address(bytes.fromhex(raw)[::-1]))
    words = [bytes.fromhex(raw[i : i + 8])[::-1] for i in range(0, 32, 8)]
    return str(ipaddress.IPv6Address(b"".join(words)))


def listening_sockets(proc_net: Path = Path("/proc/net")) -> set[tuple[str, str, int]]:
    """(protocol, local address, port) of every listening TCP socket and
    every bound UDP socket, read from /proc (no root needed)."""
    found: set[tuple[str, str, int]] = set()
    for proto in ("tcp", "tcp6", "udp", "udp6"):
        table = proc_net / proto
        try:
            lines = table.read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if len(parts) < 4:
                continue
            local, state = parts[1], parts[3]
            if proto.startswith("tcp") and state != "0A":  # LISTEN
                continue
            try:
                found.add((proto.rstrip("6"), _hex_ip(local), _hex_port(local)))
            except ValueError:
                continue
    return found


def port_in_use(
    port: int, proto: str = "tcp", address: str | None = None, sockets=None
) -> str | None:
    """The address something already listens on for `port`, or None.
    With `address`, only a listener that would clash with binding exactly
    that address counts (the same address, or a wildcard)."""
    sockets = listening_sockets() if sockets is None else sockets
    wildcards = {"0.0.0.0", "::"}
    for p, addr, prt in sockets:
        if p != proto or prt != port:
            continue
        if address is None or addr == address or addr in wildcards or address in wildcards:
            return addr
    return None


def ipv4_routes(route_file: Path = Path("/proc/net/route")) -> list[ipaddress.IPv4Network]:
    """Networks the host routes to directly (not the default route)."""
    networks = []
    try:
        lines = route_file.read_text().splitlines()[1:]
    except OSError:
        return networks
    for line in lines:
        parts = line.split()
        if len(parts) < 8:
            continue
        dest = ipaddress.IPv4Address(bytes.fromhex(parts[1])[::-1])
        mask = ipaddress.IPv4Address(bytes.fromhex(parts[7])[::-1])
        if int(mask) == 0:
            continue
        try:
            networks.append(ipaddress.IPv4Network(f"{dest}/{mask}", strict=False))
        except ValueError:
            continue
    return networks


def clashing_routes(cidrs, routes) -> list[str]:
    clashes = []
    for cidr in cidrs:
        net = ipaddress.ip_network(cidr)
        for route in routes:
            if net.overlaps(route):
                clashes.append(f"{cidr} overlaps your network {route}")
    return clashes


def can_reach(url: str, timeout: float = 6.0) -> bool:
    try:
        urllib.request.urlopen(url, timeout=timeout)  # noqa: S310 - fixed https URLs
        return True
    except urllib.error.HTTPError:
        return True  # the registry answered (401 is normal)
    except (urllib.error.URLError, OSError, ValueError):
        return False


# -- the check run -----------------------------------------------------
def run_preflight(
    answers: dict,
    host: HostInfo,
    workdir: Path,
    *,
    our_ports: set[int] | None = None,
    check_internet: bool = True,
) -> Report:
    """`our_ports` are ports SwarmForge itself already publishes (a re-run)."""
    report = Report()
    our_ports = our_ports or set()
    target = answers["target"]

    if host.os_name != "Linux":
        if target in ("compose",) and host.os_name == "Darwin":
            report.add(
                "os",
                "warn",
                "macOS works for a test install with Docker Desktop; use Linux for production",
            )
        else:
            report.add("os", "fail", f"{host.os_name} isn't supported for this target; use Linux")
    else:
        report.add("os", "ok", f"Linux ({host.arch})")

    cpus = os.cpu_count() or 1
    # Prometheus, Loki, Tempo and Grafana: about 1 GB of memory more, and
    # room for the data they keep.
    min_ram = MIN_RAM_GB + (1.0 if observability_enabled(answers) else 0.0)
    min_disk = MIN_DISK_GB + (10.0 if observability_enabled(answers) else 0.0)
    if not is_kubernetes(answers) or target == "k3s":
        report.add(
            "cpu",
            "ok" if cpus >= 2 else "warn",
            f"{cpus} CPU cores" + ("" if cpus >= 2 else " (2 or more recommended)"),
        )
        ram = memory_gb()
        if ram is None:
            report.add("memory", "warn", "couldn't read the amount of memory")
        elif ram < HARD_MIN_RAM_GB:
            report.add(
                "memory",
                "fail",
                f"{ram:.1f} GB of memory; the stack needs at least {HARD_MIN_RAM_GB} GB",
            )
        elif ram < min_ram:
            report.add(
                "memory", "warn", f"{ram:.1f} GB of memory; {min_ram:.0f} GB or more recommended"
            )
        else:
            report.add("memory", "ok", f"{ram:.1f} GB of memory")
        disk_path = (
            Path("/var/lib/docker") if target in ("compose", "swarm") else Path("/var/lib/rancher")
        )
        free = disk_free_gb(disk_path if disk_path.exists() else workdir)
        if free < HARD_MIN_DISK_GB:
            report.add(
                "disk", "fail", f"{free:.0f} GB free; at least {HARD_MIN_DISK_GB:.0f} GB is needed"
            )
        elif free < min_disk:
            report.add(
                "disk", "warn", f"{free:.0f} GB free; {min_disk:.0f} GB or more recommended"
            )
        else:
            report.add("disk", "ok", f"{free:.0f} GB free")

    if target in ("compose", "swarm"):
        if not host.docker:
            report.add("docker", "fail", "Docker isn't running (or this user can't use it)")
        elif not host.compose_v2:
            report.add("docker", "fail", "the 'docker compose' plugin (Compose v2) is missing")
        elif target == "swarm" and not host.swarm_manager:
            report.add("docker", "fail", "this node isn't a Docker Swarm manager")
        else:
            report.add("docker", "ok", f"Docker {host.docker_version}")
        sockets = listening_sockets()
        for name in ("http", "https"):
            port = int(answers["ports"][name])
            used = port_in_use(port, "tcp", sockets=sockets)
            if used and port not in our_ports:
                report.add(
                    f"port {port}",
                    "fail",
                    f"port {port} ({name}) is already in use on {used}; pick another port "
                    "or stop what uses it — the installer won't touch it",
                )
            else:
                report.add(
                    f"port {port}",
                    "ok",
                    f"port {port} ({name}) is free"
                    if not used
                    else f"port {port} is SwarmForge's own (re-run)",
                )
        if answers["dns"]["mode"] == "internal":
            dport = dns_port(answers)
            bind = answers["dns"].get("bind_ip") if target == "compose" else None
            clash = [port_in_use(dport, p, bind, sockets) for p in ("udp", "tcp")]
            clash_at = next((c for c in clash if c), None)
            if clash_at and dport not in our_ports:
                report.add(
                    "dns port",
                    "fail",
                    f"port {dport} is already used on {clash_at}"
                    + (f" (needed on {bind})" if bind else "")
                    + "; choose another address for the system's DNS server or leave it out",
                )
            else:
                report.add(
                    "dns port", "ok", f"port {dport} is free" + (f" on {bind}" if bind else "")
                )

    if is_kubernetes(answers):
        if not host.helm:
            report.add(
                "helm",
                "warn",
                "Helm isn't installed; the installer can download it into its work directory",
            )
        else:
            report.add("helm", "ok", "Helm found")
        if target == "k3s" and not host.k3s:
            report.add("k3s", "fail", "k3s isn't running here (or run the installer with sudo)")
        if target == "k3s" and dns_on_lan(answers):
            # k3s's ServiceLB opens this port on every address of the host,
            # so anything already listening on it there clashes.
            dport = dns_port(answers)
            sockets = listening_sockets()
            clash_at = next(
                (c for c in (port_in_use(dport, p, None, sockets) for p in ("udp", "tcp")) if c),
                None,
            )
            if clash_at and dport not in our_ports:
                report.add(
                    "dns port", "fail", f"port {dport} is already used on {clash_at}; pick another"
                )
            else:
                report.add("dns port", "ok", f"port {dport} is free")
        if target == "kubernetes" and not host.kube_reachable:
            report.add(
                "kubernetes", "fail", "kubectl can't reach a cluster with its current context"
            )

    if answers["tls"]["mode"] == "internal" and not host.openssl:
        report.add("openssl", "fail", "the system's own CA needs the openssl command")
    if answers["images"]["source"] == "build" and not host.docker:
        report.add(
            "images",
            "fail",
            "building the SwarmForge images needs Docker; "
            "install Docker or use images.source=registry",
        )

    if check_internet:
        reachable = [url for url in REGISTRIES if can_reach(url)]
        if len(reachable) == len(REGISTRIES):
            report.add("internet", "ok", "Docker Hub and GitHub's registry are reachable")
        else:
            report.add(
                "internet",
                "warn",
                "can't reach a container registry; the install works only if every image "
                "is already on this host or in your own registry",
            )
    return report


def k3s_cidr_clashes() -> list[str]:
    return clashing_routes(K3S_CIDRS, ipv4_routes())


def resolves_to(hostname: str) -> list[str]:
    try:
        return sorted({info[4][0] for info in socket.getaddrinfo(hostname, None)})
    except OSError:
        return []
