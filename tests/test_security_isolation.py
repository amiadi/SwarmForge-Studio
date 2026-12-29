"""Kernel-level tool isolation and tenant separation (Phase 5):
app/security/kernel_sandbox.py, app/security/egress.py and the parts of
app/security/sandbox.py that tie them to an org or personal user.

The tests that run real sandboxed tool calls need Landlock and seccomp
from the kernel and are skipped where the host doesn't offer them; the
rest (planning, proxy rules, plumbing) run everywhere.
"""

import os
import socket
import stat
import threading
import time

import pytest

from app.security import egress, kernel_sandbox, sandbox, tool_runner
from app.security.egress import EgressPolicy, EgressProxy
from app.security.sandbox import ExecutionLimits, execute_tool, tenant_directory
from app.tools.base import ToolSpec
from tests import sandbox_tools

CAPS = kernel_sandbox.capabilities()
needs_kernel_sandbox = pytest.mark.skipif(
    bool(CAPS.missing_for(network=False)),
    reason=f"kernel sandbox unavailable here: {CAPS.missing_for(network=False)}",
)
needs_network_sandbox = pytest.mark.skipif(
    bool(CAPS.missing_for(network=True)),
    reason=f"kernel network sandbox unavailable here: {CAPS.missing_for(network=True)}",
)


def _tool(handler, permissions=frozenset(), name="probe") -> ToolSpec:
    return ToolSpec(
        name=name,
        description="d",
        parameters={"type": "object"},
        handler=handler,
        isolate=True,
        permissions=permissions,
    )


@pytest.fixture
def root(tmp_path):
    return str(tmp_path / "workspaces")


def _limits(root, tenant="org-a", **kwargs) -> ExecutionLimits:
    return ExecutionLimits(
        timeout_seconds=15,
        max_output_chars=5000,
        memory_mb=512,
        tenant=tenant,
        sandbox="strict",
        workspace_root=root,
        **kwargs,
    )


def _run(handler, args, limits, permissions=frozenset()) -> str:
    return execute_tool(_tool(handler, permissions), args, limits)


# --- Tenant workspaces --------------------------------------------------------


def test_each_tenant_gets_its_own_private_directory(root):
    org = tenant_directory(root, "org-a")
    other_org = tenant_directory(root, "org-b")
    personal = tenant_directory(root, "personal:user-1")
    other_personal = tenant_directory(root, "personal:user-2")
    assert len({org, other_org, personal, other_personal}) == 4
    for path in (root, org, personal):
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o700
    # Ids never appear in paths.
    assert "org-a" not in org and "user-1" not in personal
    assert tenant_directory(root, "org-a") == org


def test_activity_tenant_is_the_org_or_the_personal_user():
    from app.durable.activities import tool_tenant

    assert tool_tenant("org-1", "user-1") == "org-1"
    assert tool_tenant("personal:user-1", "user-1") == "personal:user-1"
    assert tool_tenant(None, "user-1") == "personal:user-1"
    assert tool_tenant(None, None) is None


def test_workflow_input_carries_the_swarm_org():
    from types import SimpleNamespace

    from app.api import service
    from app.api.schemas import CredentialIn

    swarm = SimpleNamespace(
        agents=[], max_steps=3, turn_timeout_seconds=300, org_id="personal:user-9"
    )
    data = service._workflow_input(swarm, "task", CredentialIn(kind="api_key", api_key="k"))
    assert data.org_id == "personal:user-9"


def test_limits_from_settings_carry_tenant_and_org_hosts(monkeypatch):
    from app.api.config import Settings

    monkeypatch.setattr(
        "app.api.config.get_settings",
        lambda: Settings(
            tool_sandbox="best_effort",
            tool_egress_allowed_hosts="*.example.com, api.other.org",
            tool_egress_allowed_ports="443,8443",
        ),
    )
    limits = ExecutionLimits.from_settings(tenant="org-1", allowed_hosts=["api.example.com"])
    assert limits.tenant == "org-1"
    assert limits.sandbox == "best_effort"
    assert limits.egress is not None
    assert limits.egress.platform_hosts == ("*.example.com", "api.other.org")
    assert limits.egress.tenant_hosts == ("api.example.com",)
    assert limits.egress.ports == (443, 8443)


# --- What a tool may read -------------------------------------------------------


def test_read_plan_never_grants_the_workspace_tree(tmp_path):
    code = tmp_path / "code"
    (code / "app").mkdir(parents=True)
    (code / "app" / "__init__.py").write_text("")
    (code / "module.py").write_text("")
    (code / ".env").write_text("SECRET=1")
    (code / "notes.txt").write_text("private")
    workspaces = code / "workspaces"
    (workspaces / "t-abc").mkdir(parents=True)
    system = tmp_path / "system"
    (system / "lib").mkdir(parents=True)

    read, listing = kernel_sandbox.plan_read_access(
        [str(system), str(tmp_path)], [str(code)], str(workspaces)
    )

    assert str(system) in read
    assert str(code / "app") in read
    assert not any(
        path == str(workspaces) or path.startswith(str(workspaces) + os.sep)
        for path in read + listing
    )
    # tmp_path (an ancestor of the workspaces) is never granted whole.
    assert str(tmp_path) not in read


def test_import_paths_expose_code_but_not_other_files(tmp_path):
    code = tmp_path / "code"
    (code / "pkg").mkdir(parents=True)
    (code / "module.py").write_text("")
    (code / ".env").write_text("SECRET=1")
    (code / "notes.txt").write_text("private")
    read, listing = kernel_sandbox.plan_read_access([], [str(code)], str(tmp_path / "ws"))
    assert listing == [str(code)]
    assert str(code / "pkg") in read and str(code / "module.py") in read
    assert str(code / ".env") not in read and str(code / "notes.txt") not in read


def test_seccomp_program_assembles_for_every_architecture():
    for arch in kernel_sandbox._ARCH.values():
        for tcp in (False, True):
            for subprocess_ok in (False, True):
                for signal_pid in (None, 1234):
                    program = kernel_sandbox._filter(arch, tcp, subprocess_ok, signal_pid)
                    assert 0 < len(program) < 100


# --- Fail closed ------------------------------------------------------------------


def test_strict_mode_refuses_isolated_tools_on_a_host_without_the_sandbox(monkeypatch, root):
    monkeypatch.setattr(sandbox, "_CAPABILITIES", kernel_sandbox.Capabilities(0, False))
    result = _run(sandbox_tools.echo, {"text": "hi"}, _limits(root))
    assert result.startswith("Error: tool 'probe' can't run: this server can't enforce")


def test_strict_mode_refuses_network_tools_without_landlock_network_rules(monkeypatch, root):
    monkeypatch.setattr(sandbox, "_CAPABILITIES", kernel_sandbox.Capabilities(3, True))
    result = _run(sandbox_tools.echo, {}, _limits(root), frozenset({"network"}))
    assert "Landlock network rules" in result


def test_child_refuses_in_strict_mode_when_the_kernel_applies_less(monkeypatch):
    monkeypatch.setattr(kernel_sandbox, "apply", lambda **kwargs: kernel_sandbox.Applied())
    request = {"sandbox": {"mode": "strict", "read": [], "write": [], "network": False}}
    assert "sandbox incomplete" in tool_runner._apply_sandbox(request)
    request["sandbox"]["mode"] = "best_effort"
    assert tool_runner._apply_sandbox(request) is None
    assert tool_runner._apply_sandbox({"sandbox": None}) is None


# --- Real sandboxed calls: files ------------------------------------------------------


@needs_kernel_sandbox
def test_tool_can_use_its_own_directory_and_nothing_else(root, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("worker data")
    limits = _limits(root)

    assert _run(sandbox_tools.write_path, {"path": "own.txt"}, limits) == "wrote"
    assert _run(sandbox_tools.read_path, {"path": str(outside)}, limits).startswith("denied")
    assert _run(sandbox_tools.write_path, {"path": str(tmp_path / "new")}, limits).startswith(
        "denied"
    )
    assert _run(sandbox_tools.read_path, {"path": "/etc/hostname"}, limits).startswith("denied")
    assert _run(sandbox_tools.list_path, {"path": root}, limits).startswith("denied")


@needs_kernel_sandbox
def test_tool_cannot_read_the_workers_environment_or_memory(root):
    limits = _limits(root)
    for path in (f"/proc/{os.getpid()}/environ", "/proc/1/environ", f"/proc/{os.getpid()}/mem"):
        assert _run(sandbox_tools.read_path, {"path": path}, limits).startswith("denied")


@needs_kernel_sandbox
def test_tool_cannot_signal_the_worker(root):
    result = _run(sandbox_tools.signal_process, {"pid": os.getpid()}, _limits(root))
    assert result.startswith("denied")


@needs_kernel_sandbox
@pytest.mark.parametrize(
    "intruder",
    ["org-b", "personal:user-2", "org-a"],
    ids=["other-org", "personal-user", "same-org"],
)
def test_a_call_cannot_reach_another_calls_files(root, intruder):
    """Another org, a personal user, or even another call of the same org
    can't read, list or write a running call's directory."""
    victim_limits = _limits(root, tenant="org-a")
    holder: dict = {}
    thread = threading.Thread(
        target=lambda: holder.setdefault(
            "result",
            _run(
                sandbox_tools.keep_secret_for_a_while,
                {"secret": "org-a-secret", "seconds": 4},
                victim_limits,
            ),
        )
    )
    thread.start()
    victim_dir = tenant_directory(root, "org-a")
    secret_file = None
    deadline = time.monotonic() + 10
    while secret_file is None and time.monotonic() < deadline:
        for name in os.listdir(victim_dir):
            candidate = os.path.join(victim_dir, name, "secret.txt")
            if os.path.exists(candidate):
                secret_file = candidate
        time.sleep(0.05)
    assert secret_file, "the victim call never wrote its file"

    limits = _limits(root, tenant=intruder)
    read = _run(sandbox_tools.read_path, {"path": secret_file}, limits)
    listed = _run(sandbox_tools.list_path, {"path": os.path.dirname(secret_file)}, limits)
    tenant_listing = _run(sandbox_tools.list_path, {"path": victim_dir}, limits)
    overwrite = _run(sandbox_tools.write_path, {"path": secret_file}, limits)
    thread.join()

    assert holder["result"] == "done"
    for outcome in (read, listed, tenant_listing, overwrite):
        assert outcome.startswith("denied"), outcome
    assert "org-a-secret" not in read


# --- Real sandboxed calls: network ------------------------------------------------------


@pytest.fixture
def local_server():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(5)
    yield server.getsockname()[1]
    server.close()


@needs_kernel_sandbox
def test_tool_without_network_permission_has_no_sockets(root, local_server):
    limits = _limits(root)
    for handler, args in (
        (sandbox_tools.connect_tcp, {"host": "127.0.0.1", "port": local_server}),
        (sandbox_tools.open_udp, {}),
        (sandbox_tools.open_unix, {}),
        (sandbox_tools.through_proxy, {"target": "example.com:443"}),
    ):
        result = _run(handler, args, limits)
        assert result.startswith("denied") or result == "no proxy", (handler, result)


@needs_network_sandbox
def test_network_tool_can_only_reach_its_proxy(root, local_server):
    limits = _limits(root, egress=EgressPolicy(platform_hosts=("*",)))
    network = frozenset({"network"})
    direct = _run(
        sandbox_tools.connect_tcp, {"host": "127.0.0.1", "port": local_server}, limits, network
    )
    assert direct.startswith("denied"), direct
    assert _run(sandbox_tools.open_udp, {}, limits, network).startswith("denied")
    assert _run(sandbox_tools.open_unix, {}, limits, network).startswith("denied")
    assert _run(sandbox_tools.listen_tcp, {}, limits, network).startswith("denied")


@needs_network_sandbox
def test_proxy_refuses_internal_addresses_and_unlisted_hosts(root):
    limits = _limits(
        root,
        egress=EgressPolicy(platform_hosts=("*",), tenant_hosts=("api.allowed.example",)),
    )
    network = frozenset({"network"})
    loopback = _run(sandbox_tools.through_proxy, {"target": "127.0.0.1:443"}, limits, network)
    metadata = _run(sandbox_tools.through_proxy, {"target": "169.254.169.254:443"}, limits, network)
    other = _run(sandbox_tools.through_proxy, {"target": "evil.example:443"}, limits, network)
    assert " 403 " in loopback or " 403 " in metadata  # host list or address check
    assert "403" in metadata
    assert "403" in other
    assert "organization's allowed list" in other


@needs_network_sandbox
def test_proxy_refusals_are_reported_to_the_model(root):
    limits = _limits(root, egress=EgressPolicy(platform_hosts=("allowed.example",)))
    result = _run(
        sandbox_tools.through_proxy,
        {"target": "evil.example:443"},
        limits,
        frozenset({"network"}),
    )
    assert "[network access refused: evil.example" in result


# --- The proxy itself ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("host", "pattern", "expected"),
    [
        ("api.example.com", "api.example.com", True),
        ("API.example.com.", "api.example.com", True),
        ("api.example.com", "*.example.com", True),
        ("example.com", "*.example.com", False),
        ("evilexample.com", "*.example.com", False),
        ("anything.org", "*", True),
        ("api.example.com.evil.org", "api.example.com", False),
    ],
)
def test_host_patterns(host, pattern, expected):
    assert egress.host_matches(host, pattern) is expected


@pytest.mark.parametrize(
    ("address", "allow_private", "refused"),
    [
        ("93.184.216.34", False, False),
        ("2606:2800:220:1:248:1893:25c8:1946", False, False),
        ("127.0.0.1", False, True),
        ("127.0.0.1", True, True),
        ("::1", False, True),
        ("::ffff:127.0.0.1", False, True),
        ("169.254.169.254", True, True),
        ("fe80::1", True, True),
        ("10.1.2.3", False, True),
        ("10.1.2.3", True, False),
        ("192.168.1.1", False, True),
        ("100.64.0.1", False, True),
        ("0.0.0.0", True, True),
        ("224.0.0.1", True, True),
    ],
)
def test_address_rules(address, allow_private, refused):
    assert (egress.address_refusal(address, allow_private) is not None) is refused


def test_policy_combines_platform_org_and_port_rules():
    policy = EgressPolicy(
        platform_hosts=("*.example.com",), tenant_hosts=("api.example.com",), ports=(443,)
    )
    assert policy.host_refusal("api.example.com", 443) is None
    assert "port" in policy.host_refusal("api.example.com", 22)
    assert "platform" in policy.host_refusal("api.other.org", 443)
    assert "organization" in policy.host_refusal("www.example.com", 443)
    assert EgressPolicy(tenant_hosts=()).host_refusal("example.com", 443) is not None


def _proxy_request(port: int, request: bytes) -> tuple[str, socket.socket]:
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    sock.sendall(request)
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = sock.recv(4096)
        if not chunk:
            break
        head += chunk
    return head.split(b"\r\n", 1)[0].decode(), sock


def test_proxy_refuses_plain_http_and_unlisted_hosts():
    with EgressProxy(EgressPolicy(platform_hosts=("allowed.example",)), "org-x") as proxy:
        status, sock = _proxy_request(proxy.port, b"GET http://allowed.example/ HTTP/1.1\r\n\r\n")
        sock.close()
        assert " 405 " in status
        status, sock = _proxy_request(proxy.port, b"CONNECT other.example:443 HTTP/1.1\r\n\r\n")
        sock.close()
        assert " 403 " in status
        status, sock = _proxy_request(proxy.port, b"CONNECT 127.0.0.1:443 HTTP/1.1\r\n\r\n")
        sock.close()
        assert " 403 " in status
    assert any("other.example" in note for note in proxy.refused)


def test_proxy_tunnels_to_an_allowed_host(monkeypatch):
    """The happy path, against a local echo server (the address check is
    relaxed for this test only, since the server is on loopback)."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    server_port = server.getsockname()[1]

    def echo_once() -> None:
        conn, _ = server.accept()
        conn.sendall(conn.recv(100).upper())
        conn.close()

    threading.Thread(target=echo_once, daemon=True).start()
    monkeypatch.setattr(egress, "address_refusal", lambda address, allow_private: None)
    policy = EgressPolicy(platform_hosts=("localhost",), ports=(server_port,))
    with EgressProxy(policy, "org-x") as proxy:
        status, sock = _proxy_request(
            proxy.port, f"CONNECT localhost:{server_port} HTTP/1.1\r\n\r\n".encode()
        )
        assert " 200 " in status
        sock.sendall(b"hello")
        assert sock.recv(100) == b"HELLO"
        sock.close()
    server.close()


def test_proxy_checks_every_resolved_address(monkeypatch):
    """A name that resolves to a public and a private address is refused."""
    real_getaddrinfo = socket.getaddrinfo

    def fake_getaddrinfo(host, port, *args, **kwargs):
        if host != "rebind.example":
            return real_getaddrinfo(host, port, *args, **kwargs)
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port)),
        ]

    monkeypatch.setattr(egress.socket, "getaddrinfo", fake_getaddrinfo)
    with EgressProxy(EgressPolicy(), "org-x") as proxy:
        status, sock = _proxy_request(proxy.port, b"CONNECT rebind.example:443 HTTP/1.1\r\n\r\n")
        sock.close()
    assert " 403 " in status
    assert "private" in proxy.refused[0]


@needs_network_sandbox
def test_network_tool_reaches_an_allowed_host_through_the_proxy(root, monkeypatch):
    """End to end: sandboxed tool -> its proxy -> an allowed server (a
    local echo server; the public-address check is relaxed for it)."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    server_port = server.getsockname()[1]

    def echo_once() -> None:
        conn, _ = server.accept()
        conn.sendall(conn.recv(100).upper())
        conn.close()

    threading.Thread(target=echo_once, daemon=True).start()
    monkeypatch.setattr(egress, "address_refusal", lambda address, allow_private: None)
    limits = _limits(root, egress=EgressPolicy(platform_hosts=("localhost",), ports=(server_port,)))
    result = _run(
        sandbox_tools.through_proxy,
        {"target": f"localhost:{server_port}"},
        limits,
        frozenset({"network"}),
    )
    server.close()
    assert result.endswith("|PING"), result


def test_sandbox_check_reports_the_host(monkeypatch, capsys):
    from app.api.config import Settings
    from app.security import sandbox_check

    monkeypatch.setattr(sandbox_check, "get_settings", lambda: Settings(tool_sandbox="strict"))
    monkeypatch.setattr(
        kernel_sandbox, "capabilities", lambda: kernel_sandbox.Capabilities(0, False)
    )
    assert sandbox_check.main() == 1
    assert "REFUSED" in capsys.readouterr().out
    monkeypatch.setattr(
        kernel_sandbox, "capabilities", lambda: kernel_sandbox.Capabilities(7, True)
    )
    assert sandbox_check.main() == 0
    assert "full isolation available" in capsys.readouterr().out
    monkeypatch.setattr(sandbox_check, "get_settings", lambda: Settings(tool_sandbox="off"))
    assert sandbox_check.main() == 0
    assert "OFF" in capsys.readouterr().out


@needs_kernel_sandbox
def test_off_mode_keeps_the_old_behaviour(root):
    limits = ExecutionLimits(timeout_seconds=10, tenant="org-a", sandbox="off", workspace_root=root)
    assert _run(sandbox_tools.read_path, {"path": "/proc/self/status"}, limits).startswith("read:")


def test_best_effort_mode_runs_tools(root):
    limits = ExecutionLimits(
        timeout_seconds=10, tenant="org-a", sandbox="best_effort", workspace_root=root
    )
    assert _run(sandbox_tools.echo, {"text": "hi"}, limits) == "echo:hi"


def test_policy_allowed_hosts_are_validated_and_kept():
    from pydantic import ValidationError

    from app.api.schemas import ToolPolicyIn
    from app.security.tool_policy import ToolPolicy

    data = ToolPolicyIn(allowed_hosts=["api.example.com", "*.example.org", "*"])
    policy = ToolPolicy.from_dict(data.model_dump())
    assert policy.allowed_hosts == ["api.example.com", "*.example.org", "*"]
    assert ToolPolicy.from_dict(policy.to_dict()).allowed_hosts == policy.allowed_hosts
    assert ToolPolicy.from_dict({}).allowed_hosts is None
    assert ToolPolicy.from_dict({"allowed_hosts": []}).allowed_hosts == []
    for bad in ["http://example.com", "exa mple.com", "*example.com", "", "a.*.com"]:
        with pytest.raises(ValidationError):
            ToolPolicyIn(allowed_hosts=[bad])
