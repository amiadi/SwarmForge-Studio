"""Zitadel's mail server (answers["email"]): the arguments for
deploy/ensure_smtp.py, when it has to run again, and which invitation
mode the API gets.

The installer runs deploy/ensure_smtp.py inside the api image, with the
instance admin token and the mail password on its standard input. It
runs when the email settings (or the password) changed since the last
time they were applied, recorded in state["email"] as a hash, so a
re-run with nothing new doesn't touch Zitadel.
"""

from __future__ import annotations

import hashlib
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


def fingerprint(answers: dict, password: str) -> str:
    """Changes when anything that ends up in Zitadel changes."""
    email = {k: v for k, v in (answers.get("email") or {}).items() if k != "test_to"}
    blob = json.dumps(email, sort_keys=True) + "\0" + password
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def needs_apply(answers: dict, secrets: dict, state: dict) -> str | None:
    """'enable', 'disable' or None (Zitadel already matches the answers)."""
    applied = state.get("email") or {}
    if wanted(answers):
        current = fingerprint(answers, secrets.get("smtp_password", ""))
        if not applied.get("active") or applied.get("fingerprint") != current:
            return "enable"
        return None
    return "disable" if applied.get("active") else None


def member_invites(state: dict) -> str:
    """How the API hands out member invitations."""
    return "email" if (state.get("email") or {}).get("active") else "link"


def mark_applied(answers: dict, secrets: dict, state: dict, action: str) -> None:
    if action == "enable":
        state["email"] = {
            "active": True,
            "fingerprint": fingerprint(answers, secrets.get("smtp_password", "")),
        }
    else:
        state["email"] = {"active": False}
