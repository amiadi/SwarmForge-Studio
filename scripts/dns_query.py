#!/usr/bin/env python3
"""Ask one DNS server for a name's A records, with the standard library
alone, so it runs anywhere SwarmForge's images run (no dig needed).

    python3 scripts/dns_query.py <server> <name> [port]

Prints each address on its own line; nothing when the server has none.
Used by CI to check the system's own DNS server on its cluster IP:

    kubectl -n swarmforge exec -i deploy/api -c api -- python - <cluster-ip> \\
        api.swarmforge.internal < scripts/dns_query.py
"""

from __future__ import annotations

import socket
import struct
import sys


def query(server: str, name: str, port: int = 53, timeout: float = 5.0) -> list[str]:
    qname = b"".join(bytes([len(p)]) + p.encode() for p in name.strip(".").split(".")) + b"\0"
    request = struct.pack(">6H", 0x5F0E, 0x0100, 1, 0, 0, 0) + qname + struct.pack(">2H", 1, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sock.sendto(request, (server, port))
        reply = sock.recv(4096)
    found = []
    i = 12 + len(qname) + 4
    for _ in range(struct.unpack(">H", reply[6:8])[0]):
        # A compressed name is a 2-byte pointer; otherwise labels up to a zero byte.
        i += 2 if reply[i] >= 0xC0 else reply.index(b"\0", i) - i + 1
        rtype, _, _, size = struct.unpack(">2HIH", reply[i : i + 10])
        i += 10
        if rtype == 1 and size == 4:
            found.append(".".join(str(b) for b in reply[i : i + 4]))
        i += size
    return found


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4):
        sys.exit(__doc__)
    port = int(sys.argv[3]) if len(sys.argv) == 4 else 53
    for address in query(sys.argv[1], sys.argv[2], port):
        print(address)
