"""Module-level tool handlers for tests/test_security_sandbox.py.

Isolated tools are imported by name in a child process, so they have to
live in an importable module, not inside a test function.
"""

import os
import subprocess
import time


def echo(args: dict) -> str:
    return f"echo:{args.get('text', '')}"


def show_environment(args: dict) -> str:
    return ",".join(sorted(os.environ))


def where_am_i(args: dict) -> str:
    return os.getcwd()


def noisy(args: dict) -> str:
    print("this goes to stderr, not the result")
    return "quiet result"


def sleep_forever(args: dict) -> str:
    time.sleep(600)
    return "never"


def big_output(args: dict) -> str:
    return "x" * int(args.get("size", 100_000))


def eat_memory(args: dict) -> str:
    blob = bytearray(1024 * 1024 * 1024)  # 1 GiB
    return str(len(blob))


def start_process(args: dict) -> str:
    return subprocess.run(["true"], check=True).args[0]


def fail_with_secret(args: dict) -> str:
    raise RuntimeError("upstream said: invalid api_key=sk-abcdefghijklmnopqrstuvwxyz")


def crash(args: dict) -> str:
    os._exit(3)


# --- Phase 5: kernel sandbox probes (tests/test_security_isolation.py) ---


def _denied(exc: BaseException) -> str:
    return f"denied:{type(exc).__name__}:{getattr(exc, 'errno', '')}"


def read_path(args: dict) -> str:
    try:
        with open(args["path"], "rb") as handle:
            return "read:" + handle.read(200).decode("utf-8", errors="replace")
    except OSError as exc:
        return _denied(exc)


def list_path(args: dict) -> str:
    try:
        return "listed:" + ",".join(sorted(os.listdir(args["path"])))
    except OSError as exc:
        return _denied(exc)


def write_path(args: dict) -> str:
    try:
        with open(args["path"], "w") as handle:
            handle.write("x")
        return "wrote"
    except OSError as exc:
        return _denied(exc)


def keep_secret_for_a_while(args: dict) -> str:
    """Writes a secret into its own working directory, then waits, so a
    test can try to reach it from another call meanwhile."""
    with open("secret.txt", "w") as handle:
        handle.write(args["secret"])
    time.sleep(float(args.get("seconds", 4)))
    return "done"


def connect_tcp(args: dict) -> str:
    import socket

    try:
        with socket.create_connection((args["host"], int(args["port"])), timeout=3):
            return "connected"
    except OSError as exc:
        return _denied(exc)


def open_udp(args: dict) -> str:
    import socket

    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.sendto(b"x", ("8.8.8.8", 53))
        sock.close()
        return "sent"
    except OSError as exc:
        return _denied(exc)


def open_unix(args: dict) -> str:
    import socket

    try:
        socket.socket(socket.AF_UNIX, socket.SOCK_STREAM).close()
        return "opened"
    except OSError as exc:
        return _denied(exc)


def listen_tcp(args: dict) -> str:
    import socket

    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        sock.close()
        return "listening"
    except OSError as exc:
        return _denied(exc)


def through_proxy(args: dict) -> str:
    """CONNECTs through the proxy the sandbox gave this call, and returns
    the proxy's status line (and, if connected, the first bytes back)."""
    import socket
    from urllib.parse import urlsplit

    proxy = os.environ.get("HTTPS_PROXY")
    if not proxy:
        return "no proxy"
    parts = urlsplit(proxy)
    try:
        with socket.create_connection((parts.hostname, parts.port), timeout=5) as sock:
            sock.sendall(f"CONNECT {args['target']} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
            head = sock.recv(4096).decode("latin-1")
            status = head.split("\r\n", 1)[0]
            if " 200 " in status + " ":
                sock.sendall(b"ping")
                return status + "|" + sock.recv(100).decode()
            return status
    except OSError as exc:
        return _denied(exc)


def signal_process(args: dict) -> str:
    try:
        os.kill(int(args["pid"]), 0)
        return "signalled"
    except OSError as exc:
        return _denied(exc)
