"""Installer parts that touch the host: /proc parsing, certificates,
the HTTPS health check, the seed output, and a full `render` run."""

from __future__ import annotations

import json
import shutil
import ssl
import stat
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from installer import cli, health, hostsetup, preflight, tls
from installer.runner import Runner
from installer.targets.base import DeployError, parse_seed_output

TCP = """  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid
   0: 0100007F:1F90 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000
   1: 00000000:01BB 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0
   2: 0100007F:9C40 0100007F:1F90 01 00000000:00000000 00:00000000 00000000  1000
"""
UDP = """  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid
   0: 3500007F:0035 00000000:0000 07 00000000:00000000 00:00000000 00000000   101
"""
ROUTE = """Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT
eth0\t00000000\t0101A8C0\t0003\t0\t0\t0\t00000000\t0\t0\t0
eth0\t0000A8C0\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0
wg0\t00002A0A\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0
"""


@pytest.fixture
def proc_net(tmp_path):
    (tmp_path / "tcp").write_text(TCP)
    (tmp_path / "udp").write_text(UDP)
    (tmp_path / "route").write_text(ROUTE)
    return tmp_path


def test_listening_sockets_only_counts_listeners(proc_net):
    sockets = preflight.listening_sockets(proc_net)
    assert ("tcp", "127.0.0.1", 8080) in sockets
    assert ("tcp", "0.0.0.0", 443) in sockets
    assert ("udp", "127.0.0.53", 53) in sockets
    assert not any(port == 40000 for _, _, port in sockets)  # an established connection


def test_port_in_use_respects_the_bind_address(proc_net):
    sockets = preflight.listening_sockets(proc_net)
    assert preflight.port_in_use(443, "tcp", sockets=sockets)
    # systemd-resolved on 127.0.0.53:53 doesn't block 53 on the LAN address.
    assert not preflight.port_in_use(53, "udp", "192.168.1.10", sockets=sockets)
    assert preflight.port_in_use(53, "udp", sockets=sockets)


def test_route_clash_detection(proc_net):
    routes = preflight.ipv4_routes(proc_net / "route")
    assert "10.42.0.0/16" in [str(r) for r in routes]
    clashes = preflight.clashing_routes(preflight.K3S_CIDRS, routes)
    assert len(clashes) == 1 and clashes[0].startswith("10.42.0.0/16")
    flags = hostsetup.k3s_install_flags(["10.42.0.0/16"])
    assert "--cluster-cidr" in flags and hostsetup.K3S_ALT_CIDRS[0] in flags
    assert "--cluster-cidr" not in hostsetup.k3s_install_flags([])


def test_seed_output_is_the_last_json_line():
    out = 'creating org...\n{"org_id": "1", "password": "x"}\n'
    assert parse_seed_output(out)["org_id"] == "1"
    with pytest.raises(DeployError):
        parse_seed_output("Traceback ...")


def test_cli_defaults_to_install():
    assert cli.parse_args([]).command == "install"
    assert cli.parse_args(["--dry-run"]).command == "install"
    assert cli.parse_args(["status"]).command == "status"


def test_runner_redacts_secrets(tmp_path):
    runner = Runner(tmp_path / "log")
    runner.add_secrets(["supersecret"])
    runner.run(["echo", "token supersecret here"])
    text = (tmp_path / "log").read_text()
    assert "supersecret" not in text and "***" in text


def test_dry_run_changes_nothing(tmp_path):
    runner = Runner(None, dry_run=True)
    target = tmp_path / "x"
    runner.run(["touch", str(target)])
    assert not target.exists()


needs_openssl = pytest.mark.skipif(not shutil.which("openssl"), reason="openssl missing")


@needs_openssl
def test_internal_ca_issues_a_matching_certificate(tmp_path):
    runner = Runner(None)
    hosts = ["api.sf.internal", "auth.sf.internal"]
    crt, key = tls.issue_from_internal_ca(runner, tmp_path, hosts)
    assert tls.certificate_problems(runner, crt, key, hosts) == []
    assert tls.certificate_problems(runner, crt, key, ["other.example.com"])
    before = crt.read_text()
    tls.issue_from_internal_ca(runner, tmp_path, hosts)
    assert crt.read_text() == before  # re-run keeps a good certificate
    assert stat.S_IMODE((tmp_path / "ca.key").stat().st_mode) == 0o600


def test_wildcard_names():
    assert tls.name_covered("api.example.com", {"*.example.com"})
    assert not tls.name_covered("a.b.example.com", {"*.example.com"})
    assert not tls.name_covered("example.com", {"*.example.com"})


@needs_openssl
def test_health_check_over_https_with_sni(tmp_path):
    runner = Runner(None)
    hosts = ["api.sf.internal", "auth.sf.internal"]
    crt, key = tls.issue_from_internal_ca(runner, tmp_path, hosts)
    seen_hosts: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen_hosts.append(self.headers["Host"])
            body = json.dumps({"status": "ok"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(crt, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        answers = {"dns": {"api_host": hosts[0], "auth_host": hosts[1]}, "ports": {"https": port}}
        ok, results = health.wait_healthy(
            answers, "127.0.0.1", cafile=str(tmp_path / "ca.crt"), timeout_s=10, say=lambda _: None
        )
        assert ok, results
        assert f"api.sf.internal:{port}" in seen_hosts
        # Without the CA, the check fails instead of trusting anything.
        ok, results = health.wait_healthy(
            answers, "127.0.0.1", cafile=None, timeout_s=0.5, interval_s=0.1, say=lambda _: None
        )
        assert not ok
        assert any("not trusted" in r for r in results.values())
    finally:
        server.shutdown()


def test_render_writes_private_files(tmp_path, monkeypatch):
    workdir = tmp_path / "wd"
    answers = {
        "target": "compose",
        "host_ip": "10.1.2.3",
        "dns": {"mode": "internal", "domain": "sf.internal", "bind_ip": "10.1.2.3"},
        "tls": {"mode": "internal"},
        "postgres": {"mode": "bundled"},
        "ports": {"http": 18080, "https": 18443},
        "images": {"source": "registry", "api": "r/api:1", "worker": "r/worker:1"},
    }
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(answers))
    code = cli.main(
        ["render", "--answers", str(path), "--workdir", str(workdir), "--non-interactive"]
    )
    assert code == 0
    env = (workdir / "swarmforge.env").read_text()
    assert "SWARMFORGE_API_HOST='api.sf.internal'" in env
    assert stat.S_IMODE((workdir / "swarmforge.env").stat().st_mode) == 0o600
    assert (workdir / "dns" / "zone.db").read_text().count("10.1.2.3") >= 3
    saved = json.loads((workdir / "answers.json").read_text())
    assert "db_password" not in json.dumps(saved)

    answers["target"] = "k3s"
    path.write_text(json.dumps(answers))
    code = cli.main(
        ["render", "--answers", str(path), "--workdir", str(workdir), "--non-interactive"]
    )
    assert code == 0
    values = json.loads((workdir / "kubernetes" / "values.json").read_text())
    assert values["images"]["api"] == "r/api:1"
    assert stat.S_IMODE((workdir / "kubernetes" / "secret.json").stat().st_mode) == 0o600


def test_missing_answers_stop_non_interactive_render(tmp_path):
    path = tmp_path / "answers.json"
    path.write_text(json.dumps({"target": "compose", "host_ip": "10.1.2.3"}))
    code = cli.main(
        ["render", "--answers", str(path), "--workdir", str(tmp_path / "wd"), "--non-interactive"]
    )
    assert code == cli.EXIT_ANSWERS


def test_example_answers_render(tmp_path):
    example = (
        Path(__file__).resolve().parent.parent / "docs" / "deployment" / "answers.example.json"
    )
    code = cli.main(
        [
            "render",
            "--answers",
            str(example),
            "--workdir",
            str(tmp_path / "wd"),
            "--non-interactive",
        ]
    )
    assert code == 0
