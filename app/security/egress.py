"""The only way an isolated tool with the `network` permission reaches
the network: a small HTTPS (CONNECT) proxy that the worker starts for
one tool call and stops when the call ends.

The tool's process can't open a connection anywhere else (the kernel
sandbox, app/security/kernel_sandbox.py, allows TCP only to this proxy's
port). The proxy then decides, per connection:

- the host must match the platform's list
  (`SWARMFORGE_TOOL_EGRESS_ALLOWED_HOSTS`) and, if the org (or personal
  user) set one, its own policy's `allowed_hosts`;
- the port must be on `SWARMFORGE_TOOL_EGRESS_ALLOWED_PORTS`;
- every address the name resolves to must be a public one. Private,
  loopback, link-local (including cloud metadata at 169.254.169.254),
  multicast and reserved ranges are refused, so a tool can't reach the
  database, Temporal, the API, another tenant's services or the cloud
  provider's metadata endpoint. `SWARMFORGE_TOOL_EGRESS_ALLOW_PRIVATE_NETWORKS`
  lifts this for private ranges only (never loopback or link-local);
- the proxy connects to the address it checked, so a DNS answer that
  changes between the check and the connection doesn't matter.

Only CONNECT is supported, so traffic is end-to-end TLS between the tool
and the site; the proxy never sees or changes the content. Plain-HTTP
requests are refused.

Each call gets its own proxy, so one tenant's calls never share a
connection, an allowlist or a log of refusals with another's.
"""

import ipaddress
import logging
import select
import socket
import threading
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

_MAX_HEADER_BYTES = 16 * 1024
_CONNECT_TIMEOUT = 10.0
_IDLE_TIMEOUT = 300.0
# Open tunnels one call may hold at once; more are refused.
MAX_CONNECTIONS = 32


def host_matches(host: str, pattern: str) -> bool:
    """`*` matches anything, `*.example.com` any subdomain of
    example.com (not example.com itself), anything else the exact name.
    Case-insensitive."""
    host = host.lower().rstrip(".")
    pattern = pattern.strip().lower().rstrip(".")
    if pattern == "*":
        return True
    if pattern.startswith("*."):
        return host.endswith(pattern[1:])
    return host == pattern


def _matches_any(host: str, patterns: tuple[str, ...]) -> bool:
    return any(host_matches(host, pattern) for pattern in patterns)


def address_refusal(address: str, allow_private: bool) -> str | None:
    """Why a resolved address may not be reached, or None if it may."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return "not an IP address"
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_unspecified:
        return "a loopback address"
    if ip.is_link_local:
        return "a link-local address (such as a cloud metadata service)"
    if ip.is_multicast:
        return "a multicast address"
    if ip.is_global:
        return None
    if allow_private and ip.is_private:
        return None
    return "a private or reserved address"


@dataclass
class EgressPolicy:
    platform_hosts: tuple[str, ...] = ("*",)
    tenant_hosts: tuple[str, ...] | None = None  # None = no extra limit
    ports: tuple[int, ...] = (443,)
    allow_private: bool = False

    def host_refusal(self, host: str, port: int) -> str | None:
        if port not in self.ports:
            return f"port {port} isn't allowed"
        if not _matches_any(host, self.platform_hosts):
            return "the host isn't on the platform's allowed list"
        if self.tenant_hosts is not None and not _matches_any(host, self.tenant_hosts):
            return "the host isn't on your organization's allowed list"
        return None


@dataclass
class EgressProxy:
    """A CONNECT proxy on 127.0.0.1, for one tool call."""

    policy: EgressPolicy
    tenant_label: str = ""
    refused: list[str] = field(default_factory=list)
    _server: socket.socket | None = None
    _threads: list[threading.Thread] = field(default_factory=list)
    _stopping: threading.Event = field(default_factory=threading.Event)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _slots: threading.BoundedSemaphore = field(
        default_factory=lambda: threading.BoundedSemaphore(MAX_CONNECTIONS)
    )

    @property
    def port(self) -> int:
        assert self._server is not None
        return int(self._server.getsockname()[1])

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> "EgressProxy":
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", 0))
        server.listen(32)
        server.settimeout(0.2)
        self._server = server
        thread = threading.Thread(target=self._accept_loop, name="swarmforge-egress", daemon=True)
        thread.start()
        self._threads.append(thread)
        return self

    def stop(self) -> None:
        self._stopping.set()
        if self._server is not None:
            try:
                self._server.close()
            except OSError:  # pragma: no cover
                pass
        for thread in list(self._threads):
            thread.join(timeout=2)

    def __enter__(self) -> "EgressProxy":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    def _refuse(self, client: socket.socket, host: str, reason: str, status: str) -> None:
        with self._lock:
            note = f"{host} ({reason})"
            if note not in self.refused:
                self.refused.append(note)
        logger.warning("tool egress refused for %s: %s: %s", self.tenant_label, host, reason)
        body = f"Refused by SwarmForge: {host}: {reason}\n".encode()
        try:
            client.sendall(
                f"HTTP/1.1 {status}\r\nContent-Type: text/plain\r\n"
                f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                + body
            )
        except OSError:
            pass

    def _accept_loop(self) -> None:
        assert self._server is not None
        while not self._stopping.is_set():
            try:
                client, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            if not self._slots.acquire(blocking=False):
                self._refuse(client, "*", "too many open connections", "429 Too Many Requests")
                client.close()
                continue
            thread = threading.Thread(
                target=self._handle, args=(client,), name="swarmforge-egress-conn", daemon=True
            )
            thread.start()
            self._threads = [alive for alive in self._threads if alive.is_alive()]
            self._threads.append(thread)

    def _read_head(self, client: socket.socket) -> bytes | None:
        data = b""
        client.settimeout(_CONNECT_TIMEOUT)
        while b"\r\n\r\n" not in data:
            chunk = client.recv(4096)
            if not chunk:
                return None
            data += chunk
            if len(data) > _MAX_HEADER_BYTES:
                return None
        return data

    def _handle(self, client: socket.socket) -> None:
        upstream: socket.socket | None = None
        try:
            head = self._read_head(client)
            if head is None:
                return
            request_line = head.split(b"\r\n", 1)[0].decode("latin-1")
            parts = request_line.split()
            if len(parts) != 3 or parts[0].upper() != "CONNECT":
                target = parts[1] if len(parts) > 1 else "?"
                self._refuse(client, target, "only HTTPS is allowed", "405 Method Not Allowed")
                return
            host, _, port_text = parts[1].rpartition(":")
            host = host.strip("[]")
            try:
                port = int(port_text)
            except ValueError:
                self._refuse(client, parts[1], "bad target", "400 Bad Request")
                return
            reason = self.policy.host_refusal(host, port)
            if reason:
                self._refuse(client, host, reason, "403 Forbidden")
                return
            try:
                infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            except OSError:
                self._refuse(client, host, "the name doesn't resolve", "502 Bad Gateway")
                return
            addresses = []
            for family, _type, _proto, _name, sockaddr in infos:
                refusal = address_refusal(str(sockaddr[0]), self.policy.allow_private)
                if refusal:
                    self._refuse(client, host, f"it resolves to {refusal}", "403 Forbidden")
                    return
                addresses.append((family, sockaddr))
            for family, sockaddr in addresses:
                try:
                    upstream = socket.socket(family, socket.SOCK_STREAM)
                    upstream.settimeout(_CONNECT_TIMEOUT)
                    upstream.connect(sockaddr)
                    break
                except OSError:
                    if upstream is not None:
                        upstream.close()
                    upstream = None
            if upstream is None:
                self._refuse(client, host, "couldn't connect", "502 Bad Gateway")
                return
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            self._pipe(client, upstream)
        except OSError:
            pass
        finally:
            self._slots.release()
            for sock in (client, upstream):
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:  # pragma: no cover
                        pass

    def _pipe(self, client: socket.socket, upstream: socket.socket) -> None:
        sockets = [client, upstream]
        for sock in sockets:
            sock.setblocking(False)
        while not self._stopping.is_set():
            readable, _, broken = select.select(sockets, [], sockets, 0.5)
            if broken:
                return
            if not readable:
                continue
            for sock in readable:
                other = upstream if sock is client else client
                try:
                    data = sock.recv(65536)
                except BlockingIOError:
                    continue
                if not data:
                    return
                other.setblocking(True)
                other.settimeout(_IDLE_TIMEOUT)
                other.sendall(data)
                other.setblocking(False)
