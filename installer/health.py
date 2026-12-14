"""End-to-end health checks over the real HTTPS path: connects to the
host's address but sends the public hostname (SNI and Host header), so it
works before any DNS record exists and verifies the certificate the way a
client would (against the system's own CA when that's the TLS mode)."""

from __future__ import annotations

import http.client
import json
import socket
import ssl
import time
from dataclasses import dataclass

from installer import config


@dataclass
class Probe:
    name: str
    host: str
    path: str
    expect_json_ok: bool = False


def https_get(
    address: str,
    port: int,
    host: str,
    path: str,
    *,
    cafile: str | None = None,
    verify: bool = True,
    timeout: float = 10.0,
) -> tuple[int, str]:
    context = ssl.create_default_context(cafile=cafile)
    if not verify:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    raw = socket.create_connection((address, port), timeout=timeout)
    try:
        tls = context.wrap_socket(raw, server_hostname=host)
    except Exception:
        raw.close()
        raise
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    conn.sock = tls
    try:
        header_host = host if port == 443 else f"{host}:{port}"
        conn.request(
            "GET", path, headers={"Host": header_host, "User-Agent": "swarmforge-installer"}
        )
        response = conn.getresponse()
        return response.status, response.read(65536).decode("utf-8", "replace")
    finally:
        conn.close()


def probes(answers: dict) -> list[Probe]:
    api, auth = answers["dns"]["api_host"], answers["dns"]["auth_host"]
    found = [
        Probe("API is up (/healthz)", api, "/healthz", expect_json_ok=True),
        Probe("API reaches Postgres and Temporal (/readyz)", api, "/readyz", expect_json_ok=True),
        Probe("Sign-in service (Zitadel)", auth, "/debug/ready"),
        Probe("Sign-in page (login UI)", auth, "/ui/v2/login/healthy"),
        Probe("OpenID configuration", auth, "/.well-known/openid-configuration"),
    ]
    if config.observability_enabled(answers):
        found.append(Probe("Monitoring (Grafana)", config.grafana_host(answers), "/api/health"))
    return found


def wait_healthy(
    answers: dict,
    address: str,
    *,
    cafile: str | None,
    verify: bool = True,
    timeout_s: float = 600,
    interval_s: float = 5,
    say=print,
) -> tuple[bool, dict[str, str]]:
    """Polls every probe until all pass or time runs out. Returns
    (all passed, {probe name: last result})."""
    port = int(answers["ports"]["https"])
    deadline = time.monotonic() + timeout_s
    results: dict[str, str] = {}
    pending = probes(answers)
    while pending and time.monotonic() < deadline:
        still = []
        for probe in pending:
            try:
                status, body = https_get(
                    address, port, probe.host, probe.path, cafile=cafile, verify=verify
                )
                good = status == 200
                if good and probe.expect_json_ok:
                    good = json.loads(body).get("status") == "ok"
                results[probe.name] = "ok" if good else f"HTTP {status}"
            except ssl.SSLCertVerificationError as exc:
                good = False
                results[probe.name] = f"certificate not trusted: {exc.verify_message}"
            except (OSError, ValueError, http.client.HTTPException) as exc:
                good = False
                results[probe.name] = f"{type(exc).__name__}: {exc}"
            if good:
                say(f"  [ok]   {probe.name}")
            else:
                still.append(probe)
        pending = still
        if pending:
            time.sleep(interval_s)
    return not pending, results
