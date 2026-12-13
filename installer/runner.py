"""Runs commands for the installer: logs each one, never puts a secret on
a command line (secrets travel through the environment or stdin), and
supports a dry run that prints what would happen."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import time
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path


class CommandError(Exception):
    def __init__(self, args: Sequence[str], code: int, output: str) -> None:
        self.args_list = list(args)
        self.code = code
        self.output = output
        tail = "\n".join(output.strip().splitlines()[-15:])
        super().__init__(f"`{shlex.join(args)}` failed with exit code {code}\n{tail}")


class Runner:
    def __init__(self, log_path: Path | None = None, dry_run: bool = False) -> None:
        self.log_path = log_path
        self.dry_run = dry_run
        self._secrets: list[str] = []

    def add_secrets(self, values: Iterable[str]) -> None:
        """Values that must never reach the log file."""
        self._secrets.extend(v for v in values if v and len(v) >= 6)

    def redact(self, text: str) -> str:
        for value in self._secrets:
            text = text.replace(value, "***")
        return text

    def log(self, text: str) -> None:
        if self.log_path is None:
            return
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.log_path, "a", encoding="utf-8") as fh:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            fh.write(f"[{stamp}] {self.redact(text)}\n")

    @staticmethod
    def which(name: str) -> str | None:
        return shutil.which(name)

    def run(
        self,
        args: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        input_text: str | None = None,
        check: bool = True,
        capture: bool = True,
        timeout: float | None = None,
        mutating: bool = True,
        cwd: str | None = None,
        merge_stderr: bool = True,
        log_output: bool = True,
    ) -> subprocess.CompletedProcess:
        """`mutating=False` commands (reads, detection) run even in a dry run.
        `log_output=False` keeps the output out of the log (it may hold a
        one-time password)."""
        self.log("$ " + shlex.join(args))
        if self.dry_run and mutating:
            print(f"  (dry run) {shlex.join(args)}")
            return subprocess.CompletedProcess(list(args), 0, "", "")
        full_env = dict(os.environ)
        if env:
            full_env.update(env)
        try:
            result = subprocess.run(
                list(args),
                env=full_env,
                input=input_text,
                text=True,
                stdout=subprocess.PIPE if capture else None,
                stderr=(subprocess.STDOUT if merge_stderr else subprocess.PIPE)
                if capture
                else None,
                timeout=timeout,
                cwd=cwd,
            )
        except FileNotFoundError as exc:
            raise CommandError(args, 127, str(exc)) from exc
        except subprocess.TimeoutExpired as exc:
            raise CommandError(args, 124, f"timed out after {timeout}s") from exc
        output = result.stdout or ""
        if output and log_output:
            self.log(output.rstrip())
        if check and result.returncode != 0:
            raise CommandError(args, result.returncode, self.redact(output))
        return result

    def ok(self, args: Sequence[str], **kwargs) -> bool:
        """True if the command succeeds; never raises, never mutates."""
        try:
            return self.run(args, check=False, mutating=False, **kwargs).returncode == 0
        except CommandError:
            return False

    def output(self, args: Sequence[str], **kwargs) -> str:
        """Stdout of a read-only command, or "" if it fails."""
        try:
            result = self.run(args, check=False, mutating=False, merge_stderr=False, **kwargs)
        except CommandError:
            return ""
        return result.stdout.strip() if result.returncode == 0 else ""
