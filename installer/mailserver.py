"""Zitadel's mail server (answers["email"]): the arguments for
deploy/ensure_smtp.py, when it has to run again, and which invitation
mode the API gets.

The installer runs deploy/ensure_smtp.py inside the api image, with the
instance admin token and the mail password on its standard input. It
runs when the email settings (or the password) changed since the last
time they were applied, so a re-run with nothing new doesn't touch
Zitadel. The settings are recorded in state["email"] as a hash; the
password last applied stays in secrets.json (as smtp_password_applied)
and nothing derived from it goes anywhere else.
"""

from __future__ import annotations

import hashlib
import hmac
import json

# Reads the admin token, then the mail password, from stdin, so neither
# is on a command line.
EMAIL_SHELL = (
    "IFS= read -r ZITADEL_SEED_PAT; IFS= read -r SWARMFORGE_SMTP_PASSWORD || true; "
    "export ZITADEL_SEED_PAT SWARMFORGE_SMTP_PASSWORD; "
    'exec python -m deploy.ensure_smtp "$@"'
)


def wanted(answers: dict) -> bool:
    return (answers.get("email") or {}).get("mode", "none") in ("gmail", "smtp")


def setup_args(answers: dict) -> list[str]:
    email = answers.get("email") or {}
    if email.get("mode") == "gmail":
        args = ["--gmail", email["address"]]
    else:
        args = ["--host", email["host"], "--user", email.get("user") or ""]
        args += ["--sender", email["sender"]]
    if email.get("sender_name"):
        args += ["--sender-name", email["sender_name"]]
    if email.get("reply_to"):
        args += ["--reply-to", email["reply_to"]]
    if email.get("test_to"):
        args += ["--test-to", email["test_to"]]
    return args


def fingerprint(answers: dict) -> str:
    """Changes when an email setting that ends up in Zitadel changes.
    Settings only: never the password."""
    email = {k: v for k, v in (answers.get("email") or {}).items() if k != "test_to"}
    return hashlib.sha256(json.dumps(email, sort_keys=True).encode()).hexdigest()[:16]


def _password_changed(secrets: dict) -> bool:
    current = secrets.get("smtp_password", "")
    applied = secrets.get("smtp_password_applied", "")
    return not hmac.compare_digest(current.encode(), applied.encode())


def needs_apply(answers: dict, secrets: dict, state: dict) -> str | None:
    """'enable', 'disable' or None (Zitadel already matches the answers)."""
    applied = state.get("email") or {}
    if wanted(answers):
        if (
            not applied.get("active")
            or applied.get("fingerprint") != fingerprint(answers)
            or _password_changed(secrets)
        ):
            return "enable"
        return None
    return "disable" if applied.get("active") else None


def member_invites(state: dict) -> str:
    """How the API hands out member invitations."""
    return "email" if (state.get("email") or {}).get("active") else "link"


def mark_applied(answers: dict, secrets: dict, state: dict, action: str) -> None:
    """Records what Zitadel now has: the settings' hash in state, the
    password in secrets (the caller saves both files)."""
    if action == "enable":
        state["email"] = {"active": True, "fingerprint": fingerprint(answers)}
        secrets["smtp_password_applied"] = secrets.get("smtp_password", "")
    else:
        state["email"] = {"active": False}
        secrets.pop("smtp_password_applied", None)


GMAIL_SMTP = "smtp.gmail.com:465"


def grafana_smtp(answers: dict, secrets: dict) -> dict[str, str] | None:
    """Grafana's own mail server: the same one Zitadel sends with, so
    Grafana can email alerts by itself, even while the API is down (the
    admin area's backup path, docs/manual/09-monitoring.md). None when no
    mail server is set, or a login has no password to go with it."""
    if not wanted(answers):
        return None
    email = answers.get("email") or {}
    password = secrets.get("smtp_password") or ""
    if email.get("mode") == "gmail":
        if not password:
            return None
        return {
            "host": GMAIL_SMTP,
            "user": email["address"],
            "password": password,
            "from": email["address"],
            "from_name": email.get("sender_name") or "SwarmForge Studio",
        }
    user = email.get("user") or ""
    if user and not password:
        return None
    return {
        "host": email["host"],
        "user": user,
        "password": password if user else "",
        "from": email["sender"],
        "from_name": email.get("sender_name") or "SwarmForge Studio",
    }
