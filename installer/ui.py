"""Terminal questions and messages, with a non-interactive mode.

In non-interactive mode every question takes its answer from the answers
file (the caller passes it as `default`); a question with no answer stops
the installer with a clear message instead of guessing.
"""

from __future__ import annotations

import getpass
import sys
from collections.abc import Callable, Sequence


class MissingAnswer(Exception):
    """A required answer is missing in non-interactive mode."""


Option = "tuple[str, str]"  # (key, label)


class UI:
    def __init__(self, interactive: bool, out=None, inp=None) -> None:
        self.interactive = interactive
        self.out = out or sys.stdout
        self._input = inp or input
        self._color = interactive and hasattr(self.out, "isatty") and self.out.isatty()

    # -- messages -------------------------------------------------------
    def _paint(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self._color else text

    def say(self, text: str = "") -> None:
        print(text, file=self.out, flush=True)

    def heading(self, text: str) -> None:
        self.say()
        self.say(self._paint("1", f"== {text}"))

    def section(self, text: str) -> None:
        """A heading for a group of questions: only when asking."""
        if self.interactive:
            self.heading(text)

    def ok(self, text: str) -> None:
        self.say(self._paint("32", "  [ok]   ") + text)

    def warn(self, text: str) -> None:
        self.say(self._paint("33", "  [warn] ") + text)

    def fail(self, text: str) -> None:
        self.say(self._paint("31", "  [fail] ") + text)

    def info(self, text: str) -> None:
        self.say("  " + text)

    # -- questions ------------------------------------------------------
    def ask(
        self,
        question: str,
        default: str | None = None,
        *,
        help_text: str = "",
        validate: Callable[[str], str | None] | None = None,
        secret: bool = False,
        key: str = "",
    ) -> str:
        """Asks for a value. `validate` returns an error message or None."""
        if not self.interactive:
            if default is None or default == "":
                raise MissingAnswer(f"no answer for '{key or question}' in the answers file")
            error = validate(default) if validate else None
            if error:
                raise MissingAnswer(f"'{key or question}': {error}")
            return default
        if help_text:
            self.info(help_text)
        while True:
            shown = "" if (default is None or secret) else f" [{default}]"
            prompt = f"? {question}{shown}: "
            raw = getpass.getpass(prompt) if secret else self._input(prompt)
            value = raw.strip() or (default or "")
            if not value:
                self.warn("An answer is needed here.")
                continue
            error = validate(value) if validate else None
            if error:
                self.warn(error)
                continue
            return value

    def choose(
        self,
        question: str,
        options: Sequence[tuple[str, str]],
        default: str | None = None,
        *,
        key: str = "",
    ) -> str:
        keys = [k for k, _ in options]
        if not self.interactive:
            if default not in keys:
                raise MissingAnswer(
                    f"'{key or question}' must be one of {', '.join(keys)} (got {default!r})"
                )
            return default  # type: ignore[return-value]
        self.say(f"? {question}")
        for number, (k, label) in enumerate(options, start=1):
            mark = " (recommended)" if k == default else ""
            self.say(f"    {number}) {label}{mark}")
        while True:
            hint = f" [{keys.index(default) + 1}]" if default in keys else ""
            raw = self._input(f"  Choose 1-{len(options)}{hint}: ").strip()
            if not raw and default in keys:
                return default  # type: ignore[return-value]
            if raw.isdigit() and 1 <= int(raw) <= len(options):
                return keys[int(raw) - 1]
            if raw in keys:
                return raw
            self.warn("Pick one of the numbers above.")

    def confirm(self, question: str, default: bool, *, assume: bool | None = None) -> bool:
        """Yes/no. Non-interactive: `assume` (from the answers file or
        --yes) decides, and with no `assume` the safe default does."""
        if not self.interactive:
            return default if assume is None else assume
        hint = "Y/n" if default else "y/N"
        while True:
            raw = self._input(f"? {question} [{hint}]: ").strip().lower()
            if not raw:
                return default
            if raw in ("y", "yes"):
                return True
            if raw in ("n", "no"):
                return False
            self.warn("Answer y or n.")
