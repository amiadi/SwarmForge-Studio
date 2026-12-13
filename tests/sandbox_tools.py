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
