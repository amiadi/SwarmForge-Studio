"""scripts/dns_query.py reads A records out of a real DNS reply,
including one with authority and additional records after the answer
(as CoreDNS's file plugin sends)."""

from __future__ import annotations

import importlib.util
import socket
import struct
import threading
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "dns_query.py"
spec = importlib.util.spec_from_file_location("dns_query", SCRIPT)
assert spec and spec.loader
dns_query = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dns_query)


def fake_server(answers: list[bytes]) -> tuple[int, threading.Thread]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(5)

    def serve() -> None:
        with sock:
            data, peer = sock.recvfrom(512)
            question = data[12 : 12 + data[12:].index(b"\0") + 1 + 4]
            header = data[:2] + struct.pack(">5H", 0x8400, 1, len(answers), 1, 1)
            ns = b"\xc0\x0c" + struct.pack(">2HIH", 2, 1, 300, 2) + b"\xc0\x0c"
            glue = b"\xc0\x0c" + struct.pack(">2HIH", 1, 1, 300, 4) + bytes([9, 9, 9, 9])
            sock.sendto(header + question + b"".join(answers) + ns + glue, peer)

    thread = threading.Thread(target=serve)
    thread.start()
    return sock.getsockname()[1], thread


def a_record(ip: str) -> bytes:
    return b"\xc0\x0c" + struct.pack(">2HIH", 1, 1, 300, 4) + bytes(int(p) for p in ip.split("."))


def test_reads_the_answer_not_the_glue():
    port, thread = fake_server([a_record("10.1.2.3")])
    assert dns_query.query("127.0.0.1", "api.swarmforge.internal", port=port) == ["10.1.2.3"]
    thread.join()


def test_no_answer_is_an_empty_list():
    port, thread = fake_server([])
    assert dns_query.query("127.0.0.1", "example.com", port=port) == []
    thread.join()
