"""TLS certificates: checks a certificate you provide, or runs the
system's own small CA (made with the openssl command) and issues the
SwarmForge certificate from it.

The CA's key never leaves the installer's work directory. Clients have to
trust certs/ca.crt once (browsers, the operating system, API clients),
otherwise they'll warn about the certificate.
"""

from __future__ import annotations

import ipaddress
import shutil
import subprocess
import tempfile
from pathlib import Path

from installer.runner import Runner

CA_DAYS = 3650
LEAF_DAYS = 397  # what browsers accept for a server certificate


def _san_list(hosts: list[str], ips: list[str]) -> str:
    entries = [f"DNS:{h}" for h in hosts] + [f"IP:{ip}" for ip in ips]
    return ",".join(entries)


def ensure_internal_ca(runner: Runner, certs: Path) -> Path:
    """Creates certs/ca.crt + ca.key once; later runs reuse them."""
    ca_crt, ca_key = certs / "ca.crt", certs / "ca.key"
    if ca_crt.exists() and ca_key.exists():
        return ca_crt
    certs.mkdir(parents=True, exist_ok=True)
    runner.run(
        [
            "openssl",
            "req",
            "-x509",
            "-new",
            "-nodes",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:P-256",
            "-keyout",
            str(ca_key),
            "-out",
            str(ca_crt),
            "-days",
            str(CA_DAYS),
            "-subj",
            "/CN=SwarmForge internal CA/O=SwarmForge Studio",
            "-addext",
            "basicConstraints=critical,CA:TRUE,pathlen:0",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
        ]
    )
    ca_key.chmod(0o600)
    return ca_crt


def issue_from_internal_ca(
    runner: Runner, certs: Path, hosts: list[str], ips: list[str] | None = None
) -> tuple[Path, Path]:
    """Issues certs/tls.crt + tls.key for `hosts`, signed by the internal
    CA — again only when the names changed or it's close to expiring."""
    ips = ips or []
    ca_crt = ensure_internal_ca(runner, certs)
    crt, key = certs / "tls.crt", certs / "tls.key"
    if crt.exists() and key.exists() and not certificate_problems(runner, crt, key, hosts, days=30):
        return crt, key
    with tempfile.TemporaryDirectory() as tmp:
        csr = Path(tmp) / "tls.csr"
        ext = Path(tmp) / "ext.cnf"
        ext.write_text(
            "basicConstraints=CA:FALSE\n"
            "keyUsage=critical,digitalSignature,keyEncipherment\n"
            "extendedKeyUsage=serverAuth\n"
            f"subjectAltName={_san_list(hosts, ips)}\n"
        )
        runner.run(
            [
                "openssl",
                "req",
                "-new",
                "-nodes",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:P-256",
                "-keyout",
                str(key),
                "-out",
                str(csr),
                "-subj",
                f"/CN={hosts[0]}",
            ]
        )
        runner.run(
            [
                "openssl",
                "x509",
                "-req",
                "-in",
                str(csr),
                "-CA",
                str(ca_crt),
                "-CAkey",
                str(certs / "ca.key"),
                "-CAcreateserial",
                "-out",
                str(crt),
                "-days",
                str(LEAF_DAYS),
                "-sha256",
                "-extfile",
                str(ext),
            ]
        )
    key.chmod(0o600)
    # Serve the chain (leaf + CA) so clients that trust the CA verify it.
    crt.write_text(crt.read_text() + ca_crt.read_text())
    return crt, key


def _openssl_text(runner: Runner, args: list[str]) -> str:
    return runner.output(["openssl", *args])


def certificate_names(runner: Runner, crt: Path) -> set[str]:
    text = _openssl_text(runner, ["x509", "-in", str(crt), "-noout", "-ext", "subjectAltName"])
    names = set()
    for part in text.replace("\n", ",").split(","):
        part = part.strip()
        if part.startswith("DNS:"):
            names.add(part[4:].lower())
        elif part.startswith("IP Address:"):
            names.add(part[len("IP Address:") :])
    return names


def name_covered(name: str, names: set[str]) -> bool:
    name = name.lower()
    if name in names:
        return True
    parts = name.split(".", 1)
    return len(parts) == 2 and f"*.{parts[1]}" in names


def certificate_problems(
    runner: Runner, crt: Path, key: Path, hosts: list[str], days: int = 0
) -> list[str]:
    """What's wrong with a certificate/key pair for `hosts` (empty if
    nothing). `days`: also complain if it expires within that many days."""
    problems: list[str] = []
    if not crt.exists():
        return [f"no certificate at {crt}"]
    if not key.exists():
        return [f"no key at {key}"]
    if not runner.ok(["openssl", "x509", "-in", str(crt), "-noout"]):
        return [f"{crt} isn't a PEM certificate"]
    cert_pub = _openssl_text(runner, ["x509", "-in", str(crt), "-noout", "-pubkey"])
    key_pub = _openssl_text(runner, ["pkey", "-in", str(key), "-pubout"])
    if not key_pub:
        problems.append(f"{key} isn't a readable, unencrypted private key")
    elif cert_pub.strip() != key_pub.strip():
        problems.append("the key doesn't belong to the certificate")
    seconds = str(max(days, 0) * 86400)
    if not runner.ok(["openssl", "x509", "-in", str(crt), "-noout", "-checkend", seconds]):
        problems.append(
            "the certificate has expired"
            if days == 0
            else f"the certificate expires within {days} days"
        )
    names = certificate_names(runner, crt)
    missing = [h for h in hosts if not name_covered(h, names)]
    if missing:
        problems.append(f"the certificate doesn't cover {', '.join(missing)}")
    return problems


def install_provided(
    runner: Runner, certs: Path, cert_file: str, key_file: str
) -> tuple[Path, Path]:
    certs.mkdir(parents=True, exist_ok=True)
    crt, key = certs / "tls.crt", certs / "tls.key"
    src_crt, src_key = Path(cert_file).expanduser(), Path(key_file).expanduser()
    if src_crt.resolve() != crt.resolve():
        shutil.copyfile(src_crt, crt)
    if src_key.resolve() != key.resolve():
        shutil.copyfile(src_key, key)
    key.chmod(0o600)
    crt.chmod(0o644)
    return crt, key


def make_readable_for_proxy(certs: Path) -> None:
    """The proxy container reads the key as a non-owner: the certs
    directory stays private (0700 workdir) but the files must be
    readable by the container's user."""
    for name in ("tls.crt", "tls.key"):
        path = certs / name
        if path.exists():
            path.chmod(0o644)
    certs.chmod(0o755)


def is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def openssl_available() -> bool:
    try:
        return subprocess.run(["openssl", "version"], capture_output=True).returncode == 0
    except FileNotFoundError:
        return False
