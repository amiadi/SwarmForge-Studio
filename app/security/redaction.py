"""Keeps secret-looking values out of logs and error text.

Credentials pass through this app constantly — a run's LLM key, an
OAuth access token, a connector's bot token — and the usual way one
leaks is not a deliberate write but an exception message or a debug log
line that happens to include it (an HTTP library echoing a request URL
with `?access_token=...`, a provider SDK quoting the bad key back).

`redact()` replaces the value part of anything that looks like a
credential with `[REDACTED]`. It's pattern-based, so it is a safety net,
not a guarantee: a secret with no recognizable shape and no telling
`key=` / `token:` label next to it gets through. The real rule stays
"don't log secrets"; this catches the accidents.

`install_log_redaction()` applies it to every log record the process
creates (message, arguments and traceback text), whichever handler ends
up writing it.
"""

import logging
import re
from collections.abc import Callable
from typing import Any

REDACTED = "[REDACTED]"

# Values with a recognizable shape, wherever they appear.
_SHAPED = [
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE),
    re.compile(r"\bBasic\s+[A-Za-z0-9+/=]{12,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),  # OpenAI, Anthropic and similar API keys
    re.compile(r"\bxox[abeoprs]-[A-Za-z0-9-]{10,}"),  # Slack tokens
    re.compile(r"\bxapp-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),  # GitHub tokens
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),  # AWS access key ids
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),  # Google API keys
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),  # JWTs
    re.compile(r"\bsfk_[0-9a-f]{8}_[A-Za-z0-9_-]{32,}"),  # SwarmForge personal API keys
    re.compile(r"\bgAAAAA[A-Za-z0-9_-]{20,}={0,2}"),  # Fernet ciphertexts
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
]

# `label=value` / `"label": "value"` pairs where the label says it's secret.
_LABELLED = re.compile(
    r"""(?ix)
    (?P<label>
        \b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token
        |client[_-]?secret|signing[_-]?secret|webhook[_-]?secret|bot[_-]?token
        |password|passwd|secret|token|authorization|x-api-key)
    )
    (?P<sep>["']?\s*[:=]\s*["']?)
    (?P<value>(?!\[REDACTED\])[^\s"'&,;}\]]{4,})
    """
)

# URL userinfo: scheme://user:password@host
# Bounded, and anchored at the start of a scheme, so a long run of
# letters can't make it backtrack (it also runs on untrusted text).
_URL_PASSWORD = re.compile(
    r"(?P<prefix>(?<![a-z0-9+.-])[a-z][a-z0-9+.-]{0,31}://[^\s:/@]{1,256}:)"
    r"(?P<pw>[^\s@/]{1,256})(?=@)",
    re.I,
)


def redact(text: str) -> str:
    """Returns `text` with anything that looks like a credential replaced."""
    if not text:
        return text
    for pattern in _SHAPED:
        text = pattern.sub(REDACTED, text)
    text = _LABELLED.sub(lambda m: m.group("label") + m.group("sep") + REDACTED, text)
    text = _URL_PASSWORD.sub(lambda m: m.group("prefix") + REDACTED, text)
    return text


_SECRET_KEY_NAMES = re.compile(
    r"(?i)(api[_-]?key|token|secret|password|passwd|credential|authorization|cookie|private[_-]?key)"
)


def redact_mapping(value: Any, max_string: int = 1000) -> Any:
    """Recursively copies a JSON-like value, dropping the values of keys
    whose names say they're secret, redacting string values, and
    truncating long strings — for anything stored or logged as "details".
    """
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if _SECRET_KEY_NAMES.search(key_str):
                out[key_str] = REDACTED
            else:
                out[key_str] = redact_mapping(item, max_string)
        return out
    if isinstance(value, list | tuple):
        return [redact_mapping(item, max_string) for item in value]
    if isinstance(value, str):
        cleaned = redact(value)
        return cleaned if len(cleaned) <= max_string else cleaned[:max_string] + "…"
    if value is None or isinstance(value, bool | int | float):
        return value
    return redact_mapping(str(value), max_string)


_installed_factory: Callable[..., logging.LogRecord] | None = None
_previous_factory: Callable[..., logging.LogRecord] | None = None
_formatter = logging.Formatter()


def _redacting_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
    assert _previous_factory is not None
    record = _previous_factory(*args, **kwargs)
    try:
        message = record.getMessage()
    except Exception:  # a bad format string: leave it for logging's own error path
        return record
    record.msg = redact(message)
    record.args = None
    if record.exc_info and not record.exc_text:
        record.exc_text = redact(_formatter.formatException(record.exc_info))
    return record


def install_log_redaction() -> None:
    """Makes every log record this process creates pass through `redact`.
    Safe to call more than once.
    """
    global _installed_factory, _previous_factory
    current = logging.getLogRecordFactory()
    if current is _redacting_factory:
        return
    _previous_factory = current
    _installed_factory = _redacting_factory
    logging.setLogRecordFactory(_redacting_factory)


def uninstall_log_redaction() -> None:
    """Restores the record factory that was active before install (tests)."""
    global _installed_factory, _previous_factory
    if logging.getLogRecordFactory() is _redacting_factory and _previous_factory is not None:
        logging.setLogRecordFactory(_previous_factory)
    _installed_factory = None
    _previous_factory = None
