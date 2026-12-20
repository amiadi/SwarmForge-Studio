"""Kernel-enforced limits for an isolated tool call, applied by the
child process to itself (app/security/tool_runner.py) before any tool
code is imported. Linux only, no root and no extra packages needed:

- **Landlock** (Linux 5.13+): the process can read only the Python
  runtime, its import path and a few system directories (libraries, TLS
  certificates, time zones), and can write only its own per-call
  working directory. Nothing else on disk is reachable: not other
  tenants' working directories, not /proc (so not the worker's
  environment), not /tmp, not mounted secrets. On Linux 6.7+ (Landlock
  ABI 4) TCP is restricted too: the process can connect only to the
  egress proxy's port and can't listen. On 6.12+ (ABI 6) it also can't
  signal processes outside its sandbox or reach abstract UNIX sockets.
- **seccomp**: socket creation is refused except for plain TCP (and
  then only when the tool declares the `network` permission), so no UDP
  (DNS tunnelling), raw sockets, netlink or UNIX sockets; `ptrace`,
  `process_vm_readv/writev` and `io_uring` are refused; and unless the
  tool declares `subprocess`, so are `fork`/`clone`/`execve`.

`no_new_privs` is set first, which both require and which also stops a
setuid binary from regaining privileges.

Everything here is best-effort detectable: `capabilities()` reports
what this kernel and container allow, and `apply()` returns what it
actually applied, so the caller can refuse to run a tool when its
sandbox mode demands more than the host offers.
"""

import ctypes
import os
import platform
import struct
from dataclasses import dataclass, field
from typing import Any

# --- syscalls and constants ---------------------------------------------------

_SYS_LANDLOCK_CREATE_RULESET = 444
_SYS_LANDLOCK_ADD_RULE = 445
_SYS_LANDLOCK_RESTRICT_SELF = 446
_LANDLOCK_CREATE_RULESET_VERSION = 1
_LANDLOCK_RULE_PATH_BENEATH = 1
_LANDLOCK_RULE_NET_PORT = 2

_FS_EXECUTE = 1 << 0
_FS_WRITE_FILE = 1 << 1
_FS_READ_FILE = 1 << 2
_FS_READ_DIR = 1 << 3
_FS_TRUNCATE = 1 << 14
_FS_IOCTL_DEV = 1 << 15
_FILE_ONLY_RIGHTS = _FS_EXECUTE | _FS_WRITE_FILE | _FS_READ_FILE | _FS_TRUNCATE | _FS_IOCTL_DEV
_READ_RIGHTS = _FS_EXECUTE | _FS_READ_FILE | _FS_READ_DIR
_NET_BIND_TCP = 1 << 0
_NET_CONNECT_TCP = 1 << 1
_SCOPE_ABSTRACT_UNIX_SOCKET = 1 << 0
_SCOPE_SIGNAL = 1 << 1

_PR_SET_NO_NEW_PRIVS = 38
_PR_SET_SECCOMP = 22
_SECCOMP_MODE_FILTER = 2
_O_PATH = 0o10000000
_O_CLOEXEC = 0o2000000

# Same number on every architecture (added after the syscall tables
# were unified): pidfd_send_signal, pidfd_open, pidfd_getfd,
# process_madvise.
_PIDFD_SYSCALLS = (424, 434, 438, 440)

_AF_INET = 2
_AF_INET6 = 10
_SOCK_STREAM = 1
_IPPROTO_TCP = 6
_EPERM = 1

# Per-architecture audit arch and syscall numbers used by the filter.
_ARCH: dict[str, dict[str, Any]] = {
    "x86_64": {
        "audit": 0xC000003E,
        "x32_bit": 0x40000000,
        "socket": 41,
        "ptrace": 101,
        "process_vm_readv": 310,
        "process_vm_writev": 311,
        "io_uring_setup": 425,
        "process": [56, 57, 58, 59, 322, 435],  # clone fork vfork execve execveat clone3
        "kill": 62,
        "tkill": 200,
        "tgkill": 234,
        "rt_sigqueueinfo": 129,
        "rt_tgsigqueueinfo": 297,
    },
    "aarch64": {
        "audit": 0xC00000B7,
        "x32_bit": None,
        "socket": 198,
        "ptrace": 117,
        "process_vm_readv": 270,
        "process_vm_writev": 271,
        "io_uring_setup": 425,
        "process": [220, 221, 281, 435],  # clone execve execveat clone3
        "kill": 129,
        "tkill": 130,
        "tgkill": 131,
        "rt_sigqueueinfo": 138,
        "rt_tgsigqueueinfo": 240,
    },
}


def _libc() -> ctypes.CDLL | None:
    if platform.system() != "Linux":
        return None
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        libc.syscall.restype = ctypes.c_long
        libc.prctl.restype = ctypes.c_int
        return libc
    except OSError:  # pragma: no cover
        return None


def _machine() -> str:
    machine = platform.machine().lower()
    return {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)


def landlock_abi() -> int:
    """The Landlock ABI version this kernel offers, 0 if none."""
    libc = _libc()
    if libc is None:
        return 0
    version = libc.syscall(
        _SYS_LANDLOCK_CREATE_RULESET, None, ctypes.c_size_t(0), _LANDLOCK_CREATE_RULESET_VERSION
    )
    return int(version) if version > 0 else 0


def seccomp_supported() -> bool:
    return _libc() is not None and _machine() in _ARCH


@dataclass(frozen=True)
class Capabilities:
    landlock_abi: int
    seccomp: bool

    @property
    def filesystem(self) -> bool:
        return self.landlock_abi >= 1

    @property
    def network(self) -> bool:
        return self.landlock_abi >= 4

    def missing_for(self, *, network: bool) -> list[str]:
        """What a strict sandbox needs and this host lacks."""
        missing = []
        if not self.filesystem:
            missing.append("Landlock filesystem rules (Linux 5.13+)")
        if not self.seccomp:
            missing.append("seccomp filters (Linux on x86_64 or arm64)")
        if network and not self.network:
            missing.append("Landlock network rules (Linux 6.7+)")
        return missing


def capabilities() -> Capabilities:
    return Capabilities(landlock_abi=landlock_abi(), seccomp=seccomp_supported())


@dataclass
class Applied:
    """What `apply` actually enforced."""

    no_new_privs: bool = False
    landlock_abi: int = 0
    filesystem: bool = False
    network: bool = False
    scoped: bool = False
    seccomp: bool = False
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "no_new_privs": self.no_new_privs,
            "landlock_abi": self.landlock_abi,
            "filesystem": self.filesystem,
            "network": self.network,
            "scoped": self.scoped,
            "seccomp": self.seccomp,
            "errors": list(self.errors),
        }


# --- Landlock -----------------------------------------------------------------


def _fs_rights(abi: int) -> int:
    rights = (1 << 13) - 1  # ABI 1: bits 0-12
    if abi >= 2:
        rights |= 1 << 13  # REFER
    if abi >= 3:
        rights |= _FS_TRUNCATE
    if abi >= 5:
        rights |= _FS_IOCTL_DEV
    return rights


def _landlock(
    libc: ctypes.CDLL,
    abi: int,
    read_paths: list[str],
    list_paths: list[str],
    write_paths: list[str],
    connect_ports: list[int] | None,
    applied: Applied,
) -> None:
    handled_fs = _fs_rights(abi)
    restrict_net = abi >= 4 and connect_ports is not None
    handled_net = (_NET_BIND_TCP | _NET_CONNECT_TCP) if restrict_net else 0
    scoped = (_SCOPE_ABSTRACT_UNIX_SOCKET | _SCOPE_SIGNAL) if abi >= 6 else 0
    if abi >= 6:
        attr = struct.pack("=QQQ", handled_fs, handled_net, scoped)
    elif abi >= 4:
        attr = struct.pack("=QQ", handled_fs, handled_net)
    else:
        attr = struct.pack("=Q", handled_fs)
    attr_buf = ctypes.create_string_buffer(attr, len(attr))
    ruleset = libc.syscall(_SYS_LANDLOCK_CREATE_RULESET, attr_buf, ctypes.c_size_t(len(attr)), 0)
    if ruleset < 0:
        applied.errors.append(f"landlock_create_ruleset: {os.strerror(ctypes.get_errno())}")
        return
    try:
        grants = ((read_paths, _READ_RIGHTS), (list_paths, _FS_READ_DIR), (write_paths, handled_fs))
        for paths, rights in grants:
            for path in paths:
                try:
                    fd = os.open(path, _O_PATH | _O_CLOEXEC)
                except OSError:
                    continue  # a listed path that doesn't exist here
                try:
                    allowed = rights & handled_fs
                    if not os.path.isdir(path):
                        allowed &= _FILE_ONLY_RIGHTS
                    if not allowed:
                        continue
                    rule = ctypes.create_string_buffer(struct.pack("=Qi", allowed, fd), 12)
                    if (
                        libc.syscall(
                            _SYS_LANDLOCK_ADD_RULE, ruleset, _LANDLOCK_RULE_PATH_BENEATH, rule, 0
                        )
                        < 0
                    ):
                        applied.errors.append(
                            f"landlock rule for {path}: {os.strerror(ctypes.get_errno())}"
                        )
                finally:
                    os.close(fd)
        for port in (connect_ports or []) if handled_net else []:
            rule = ctypes.create_string_buffer(struct.pack("=QQ", _NET_CONNECT_TCP, port), 16)
            if libc.syscall(_SYS_LANDLOCK_ADD_RULE, ruleset, _LANDLOCK_RULE_NET_PORT, rule, 0) < 0:
                applied.errors.append(f"landlock port rule: {os.strerror(ctypes.get_errno())}")
        if libc.syscall(_SYS_LANDLOCK_RESTRICT_SELF, ruleset, 0) < 0:
            applied.errors.append(f"landlock_restrict_self: {os.strerror(ctypes.get_errno())}")
            return
        applied.landlock_abi = abi
        applied.filesystem = True
        applied.network = bool(handled_net)
        applied.scoped = bool(scoped)
    finally:
        os.close(ruleset)


# --- seccomp ------------------------------------------------------------------

_LD_W_ABS = 0x20
_JEQ_K = 0x15
_JGE_K = 0x35
_AND_K = 0x54
_RET_K = 0x06
_RET_ALLOW = 0x7FFF0000
_RET_KILL_PROCESS = 0x80000000
_RET_DENY = 0x00050000 | _EPERM  # SECCOMP_RET_ERRNO | EPERM


def _filter(
    arch: dict, allow_tcp: bool, allow_subprocess: bool, signal_pid: int | None
) -> list[tuple[int, int, int, int]]:
    """A classic-BPF seccomp program, assembled with symbolic jumps.

    `signal_pid`: when given, signals may only be sent to that process
    (and its process group); used where Landlock can't scope signals.
    """
    program: list[tuple] = []  # (code, jt_label|0, jf_label|0, k)

    def op(code: int, k: int = 0, jt: str | int = 0, jf: str | int = 0) -> None:
        program.append((code, jt, jf, k))

    def label(name: str) -> None:
        program.append(("label", name))

    op(_LD_W_ABS, 4)  # arch
    op(_JEQ_K, arch["audit"], jt=0, jf="kill")
    op(_LD_W_ABS, 0)  # syscall number
    if arch["x32_bit"]:
        op(_JGE_K, arch["x32_bit"], jt="deny", jf=0)
    denied = [
        arch["ptrace"],
        arch["process_vm_readv"],
        arch["process_vm_writev"],
        arch["io_uring_setup"],
        *_PIDFD_SYSCALLS,
    ]
    if not allow_subprocess:
        denied += arch["process"]
    for number in denied:
        op(_JEQ_K, number, jt="deny", jf=0)
    op(_JEQ_K, arch["socket"], jt="socket", jf=0)
    if signal_pid is not None:
        op(_JEQ_K, arch["kill"], jt="kill_target", jf=0)
        for name in ("tkill", "tgkill", "rt_sigqueueinfo", "rt_tgsigqueueinfo"):
            op(_JEQ_K, arch[name], jt="own_target", jf=0)
    op(_RET_K, _RET_ALLOW)
    if signal_pid is not None:
        label("kill_target")
        op(_LD_W_ABS, 16)  # pid (arg 0, low 32 bits)
        op(_JEQ_K, 0, jt="allow", jf=0)  # own process group
        op(_JEQ_K, (-signal_pid) & 0xFFFFFFFF, jt="allow", jf="own_pid")
        label("own_target")
        op(_LD_W_ABS, 16)
        label("own_pid")
        op(_JEQ_K, signal_pid, jt="allow", jf="deny")
    label("socket")
    if allow_tcp:
        op(_LD_W_ABS, 16)  # domain (low 32 bits of arg 0)
        op(_JEQ_K, _AF_INET, jt="type", jf=0)
        op(_JEQ_K, _AF_INET6, jt="type", jf="deny")
        label("type")
        op(_LD_W_ABS, 24)  # type (arg 1), without SOCK_NONBLOCK/SOCK_CLOEXEC
        op(_AND_K, 0xF)
        op(_JEQ_K, _SOCK_STREAM, jt=0, jf="deny")
        op(_LD_W_ABS, 32)  # protocol (arg 2): default or TCP only
        op(_JEQ_K, 0, jt="allow", jf=0)
        op(_JEQ_K, _IPPROTO_TCP, jt="allow", jf="deny")
    label("deny")
    op(_RET_K, _RET_DENY)
    label("kill")
    op(_RET_K, _RET_KILL_PROCESS)
    label("allow")
    op(_RET_K, _RET_ALLOW)

    # Resolve labels into relative jump offsets.
    positions: dict[str, int] = {}
    index = 0
    for item in program:
        if item[0] == "label":
            positions[item[1]] = index
        else:
            index += 1
    resolved = []
    index = 0
    for item in program:
        if item[0] == "label":
            continue
        code, jt, jf, k = item

        def offset(target: str | int, at: int = index) -> int:
            if isinstance(target, str):
                distance = positions[target] - at - 1
                if not 0 <= distance <= 255:  # pragma: no cover - program is small
                    raise ValueError("seccomp jump out of range")
                return distance
            return target

        resolved.append((code, offset(jt), offset(jf), k))
        index += 1
    return resolved


def _seccomp(
    libc: ctypes.CDLL,
    allow_tcp: bool,
    allow_subprocess: bool,
    signal_pid: int | None,
    applied: Applied,
) -> None:
    arch = _ARCH.get(_machine())
    if arch is None:
        applied.errors.append(f"seccomp: unsupported architecture {platform.machine()}")
        return
    instructions = _filter(arch, allow_tcp, allow_subprocess, signal_pid)
    raw = b"".join(struct.pack("=HBBI", code, jt, jf, k) for code, jt, jf, k in instructions)
    buffer = ctypes.create_string_buffer(raw, len(raw))

    class _SockFprog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]

    prog = _SockFprog(len(instructions), ctypes.cast(buffer, ctypes.c_void_p))
    if libc.prctl(_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, ctypes.byref(prog), 0, 0) != 0:
        applied.errors.append(f"seccomp: {os.strerror(ctypes.get_errno())}")
        return
    applied.seccomp = True


# --- entry point --------------------------------------------------------------


def apply(
    *,
    read_paths: list[str],
    write_paths: list[str],
    allow_network: bool,
    proxy_port: int | None,
    allow_subprocess: bool,
    list_paths: list[str] | None = None,
) -> Applied:
    """Restricts the calling process for the rest of its life. Irreversible.

    `read_paths`: readable and executable, with everything beneath them.
    `list_paths`: only their directory listings (names) can be read.
    `write_paths`: full access, with everything beneath them.
    `allow_network` False: no socket can be created at all.
    `allow_network` True: TCP only, and (with Landlock ABI 4+) only to
    `proxy_port` on the loopback-reachable proxy.
    """
    applied = Applied()
    libc = _libc()
    if libc is None:
        applied.errors.append("not Linux")
        return applied
    if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        applied.errors.append(f"no_new_privs: {os.strerror(ctypes.get_errno())}")
        return applied
    applied.no_new_privs = True
    abi = landlock_abi()
    if abi >= 1:
        ports = [proxy_port] if (allow_network and proxy_port) else []
        _landlock(libc, abi, read_paths, list_paths or [], write_paths, ports, applied)
    else:
        applied.errors.append("landlock: not available")
    # Where Landlock can't keep signals inside the sandbox (before Linux
    # 6.12), seccomp does it, unless the tool may start its own processes
    # and so must be able to signal them.
    signal_pid = None if (applied.scoped or allow_subprocess) else os.getpid()
    _seccomp(libc, allow_network, allow_subprocess, signal_pid, applied)
    return applied


# --- what to make readable ------------------------------------------------------

# Files Python can import from (or that point at more import paths).
_PYTHON_FILE_SUFFIXES = (".py", ".pyc", ".pth", ".so", ".pyd", ".zip", ".egg", ".egg-link")


def _real(path: str) -> str:
    return os.path.realpath(os.path.abspath(path))


def _contains(parent: str, child: str) -> bool:
    """True if `child` is `parent` or beneath it (both real paths)."""
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def plan_read_access(
    system_paths: list[str],
    import_paths: list[str],
    protected: str,
) -> tuple[list[str], list[str]]:
    """Which paths a tool may read (`read`) and only list (`listing`).

    `system_paths` become readable whole. `import_paths` (sys.path
    entries) are narrower: their listing, plus only the subdirectories
    and Python files in them, so a stray `.env` or key file next to the
    code isn't readable. Nothing that contains `protected` (the root of
    every tenant's working directories) is ever granted whole: its other
    children are granted instead, recursively, so no tool can see into
    another tenant's (or another call's) directory.
    """
    protected = _real(protected)
    read: list[str] = []
    listing: list[str] = []

    def covered(path: str) -> bool:
        return any(_contains(granted, path) for granted in read)

    def children(path: str) -> list[os.DirEntry]:
        try:
            with os.scandir(path) as entries:
                return sorted(entries, key=lambda entry: entry.name)
        except OSError:
            return []

    def grant_whole(path: str) -> None:
        if covered(path) or _contains(protected, path):
            return  # already granted, or inside the protected tree
        if _contains(path, protected):
            for entry in children(path):
                grant_whole(_real(entry.path))
            return
        read.append(path)

    def grant_imports(path: str) -> None:
        if covered(path) or _contains(protected, path):
            return
        if not _contains(path, protected):
            listing.append(path)
        for entry in children(path):
            if entry.name.startswith("."):
                continue
            child = _real(entry.path)
            try:
                is_dir = entry.is_dir()
            except OSError:
                continue
            if is_dir or entry.name.endswith(_PYTHON_FILE_SUFFIXES):
                grant_whole(child)

    for path in system_paths:
        if os.path.exists(path):
            grant_whole(_real(path))
    for path in import_paths:
        if path and os.path.isdir(path):
            grant_imports(_real(path))
        elif path and os.path.isfile(path):  # e.g. pythonXY.zip
            grant_whole(_real(path))
    return read, listing
