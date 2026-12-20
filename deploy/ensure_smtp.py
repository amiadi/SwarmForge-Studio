"""Sets up (idempotently) the mail server Zitadel sends its emails
through: member invitations from `/v1/members`, password resets, email
verification. Without one, Zitadel sends nothing, and the API hands
invitations back as a link instead (`SWARMFORGE_MEMBER_INVITES=link`).

It adds one SMTP email provider to the Zitadel instance (or updates the
one it added before, found by its description "SwarmForge SMTP"),
optionally sends a test email through it, and makes it the instance's
active email provider. Every org of the instance uses it.

The mail password (for Gmail: an *app password*, docs/deployment/email.md)
never goes on a command line or into a log. It's read from, in order:
  --password-file FILE          a file holding only the password
  SWARMFORGE_SMTP_PASSWORD_FILE the same, as an env var
  SWARMFORGE_SMTP_PASSWORD      the password itself (a Kubernetes Secret
                                mounted as an env var, or a value a
                                wrapper read from stdin)

Admin credential: like deploy/seed_admin_org.py, an instance admin's
token (IAM_OWNER) in ZITADEL_SEED_PAT, for example what
./scripts/get_admin_token.sh prints. ZITADEL_SEED_ISSUER is where to
reach Zitadel (default http://localhost:8081) and ZITADEL_SEED_HOST the
Host header to send when that isn't the public address.

Usage (Gmail; the address is both the login and the sender):
  ZITADEL_SEED_PAT=<token> python -m deploy.ensure_smtp \
      --gmail you@gmail.com --password-file ~/.swarmforge-smtp-password \
      --test-to someone@example.com

Any other SMTP server:
  ZITADEL_SEED_PAT=<token> python -m deploy.ensure_smtp \
      --host smtp.example.com:587 --user mailer --sender noreply@example.com \
      --password-file /run/secrets/smtp-password

Back to link-mode invitations (deactivates the provider, keeps it):
  ZITADEL_SEED_PAT=<token> python -m deploy.ensure_smtp --disable
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from pathlib import Path

import httpx

DESCRIPTION = "SwarmForge SMTP"
GMAIL_HOST = "smtp.gmail.com:465"
DEFAULT_SENDER_NAME = "SwarmForge Studio"
ACTIVE = "EMAIL_PROVIDER_ACTIVE"


class SmtpSetupError(RuntimeError):
    pass


@dataclass
class SmtpSettings:
    host: str
    user: str
    password: str
    sender_address: str
    sender_name: str = DEFAULT_SENDER_NAME
    reply_to: str = ""
    tls: bool = True

    def body(self, with_password: bool = True) -> dict:
        """The request body Zitadel's admin API takes for adding or
        updating an SMTP email provider (password as plain auth).

        An update leaves the password out: Zitadel sets it through its own
        endpoint (set_password), because a config update that carries it
        breaks Zitadel's smtp_configs projection on newer versions."""
        body: dict = {
            "senderAddress": self.sender_address,
            "senderName": self.sender_name,
            "tls": self.tls,
            "host": self.host,
            "user": self.user,
            "replyToAddress": self.reply_to,
            "description": DESCRIPTION,
        }
        if not with_password:
            return body
        if self.user:
            body["plain"] = {"password": self.password}
        else:
            body["none"] = {}
        return body


def _base_url() -> str:
    return os.environ.get("ZITADEL_SEED_ISSUER", "http://localhost:8081")


class Zitadel:
    def __init__(self, pat: str, secrets: tuple[str, ...] = ()) -> None:
        self.pat = pat
        self._secrets = tuple(s for s in (pat, *secrets) if s)

    def _redact(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "***")
        return text

    def request(
        self, method: str, path: str, json: dict | None = None, ok: tuple[int, ...] = ()
    ) -> tuple[int, dict]:
        headers = {"Authorization": f"Bearer {self.pat}", "Content-Type": "application/json"}
        host = os.environ.get("ZITADEL_SEED_HOST")
        if host:
            headers["Host"] = host
        response = httpx.request(
            method, f"{_base_url()}{path}", headers=headers, json=json, timeout=60.0
        )
        if response.status_code >= 400 and response.status_code not in ok:
            try:
                message = response.json().get("message") or response.text
            except ValueError:
                message = response.text
            raise SmtpSetupError(
                f"{method} {path}: Zitadel answered {response.status_code}: "
                f"{self._redact(str(message))[:500]}"
            )
        return response.status_code, (response.json() if response.content else {})


def find_provider(z: Zitadel) -> dict | None:
    """The SMTP provider this script added before, if any."""
    _, found = z.request("POST", "/admin/v1/email/_search", {})
    for provider in found.get("result", []):
        if provider.get("description") == DESCRIPTION and "smtp" in provider:
            return dict(provider)
    return None


def check_sender_policy(z: Zitadel, sender: str) -> None:
    """Zitadel refuses to send from an address outside its own domain
    when the instance's domain policy says so (off by default)."""
    _, result = z.request("GET", "/admin/v1/policies/domain")
    policy = result.get("policy") or {}
    if policy.get("smtpSenderAddressMatchesInstanceDomain"):
        raise SmtpSetupError(
            f"this Zitadel instance only sends from its own domain, so it can't send as "
            f"{sender}. Turn off 'SMTP sender address matches instance domain' in Zitadel's "
            "console (Default settings, Domain settings) and run this again."
        )


def send_test(z: Zitadel, settings: SmtpSettings, provider_id: str, test_to: str) -> bool:
    """Has Zitadel send a test email through the saved provider. False
    when this Zitadel can't; any other failure (a wrong password, say)
    raises.

    The test-by-id call (/email/smtp/{id}/_test) answers 501 on Zitadel
    v4 (its handler is registered under another name), so on a 501 this
    falls back to the call that takes the settings: given the provider's
    id and no password, Zitadel uses the password it keeps."""
    status, _ = z.request(
        "POST",
        f"/admin/v1/email/smtp/{provider_id}/_test",
        {"receiverAddress": test_to},
        ok=(501,),
    )
    if status != 501:
        return True
    body = settings.body(with_password=False)
    status, _ = z.request(
        "POST",
        "/admin/v1/email/smtp/_test",
        {
            "senderAddress": body["senderAddress"],
            "senderName": body["senderName"],
            "tls": body["tls"],
            "host": body["host"],
            "user": body["user"],
            "password": "",
            "receiverAddress": test_to,
            "id": provider_id,
        },
        ok=(501,),
    )
    return status != 501


def ensure(z: Zitadel, settings: SmtpSettings, test_to: str | None = None) -> str:
    """Adds or updates the provider, tests it if asked, activates it.
    Returns its id."""
    check_sender_policy(z, settings.sender_address)
    existing = find_provider(z)
    if existing:
        provider_id = str(existing["id"])
        z.request("PUT", f"/admin/v1/email/smtp/{provider_id}", settings.body(with_password=False))
        if settings.user:
            z.request(
                "PUT",
                f"/admin/v1/email/smtp/{provider_id}/password",
                {"password": settings.password},
            )
        print(f"Updated the SMTP provider ({provider_id}): {settings.host}")
    else:
        _, created = z.request("POST", "/admin/v1/email/smtp", settings.body())
        provider_id = str(created["id"])
        print(f"Added an SMTP provider ({provider_id}): {settings.host}")

    if test_to:
        print(f"Sending a test email to {test_to}...")
        if send_test(z, settings, provider_id, test_to):
            print("Test email sent.")
        else:
            print(
                "This Zitadel version can't send a test email (501), so the settings "
                "weren't tested. Invite someone to check that email goes out."
            )

    if existing and existing.get("state") == ACTIVE:
        print("It was already the active email provider.")
    else:
        z.request("POST", f"/admin/v1/email/{provider_id}/_activate", {})
        print("It's now the active email provider: Zitadel sends its emails through it.")
    return provider_id


def disable(z: Zitadel) -> bool:
    existing = find_provider(z)
    if not existing or existing.get("state") != ACTIVE:
        print("No active SwarmForge SMTP provider: nothing to turn off.")
        return False
    z.request("POST", f"/admin/v1/email/{existing['id']}/_deactivate", {})
    print("Turned off the SMTP provider: Zitadel sends no email now.")
    return True


def read_password(password_file: str | None, gmail: bool) -> str:
    path = password_file or os.environ.get("SWARMFORGE_SMTP_PASSWORD_FILE")
    if path:
        try:
            password = Path(path).expanduser().read_text(encoding="utf-8")
        except OSError as exc:
            raise SmtpSetupError(f"can't read the password file {path}: {exc.strerror}") from exc
    else:
        password = os.environ.get("SWARMFORGE_SMTP_PASSWORD", "")
    password = password.strip("\r\n")
    if gmail:
        # Google shows an app password as four groups of four letters;
        # the spaces aren't part of it.
        password = "".join(password.split())
    if not password:
        raise SmtpSetupError(
            "no mail password: give --password-file, or set SWARMFORGE_SMTP_PASSWORD_FILE "
            "or SWARMFORGE_SMTP_PASSWORD"
        )
    return password


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def settings_from_args(args: argparse.Namespace) -> SmtpSettings:
    env = os.environ.get
    gmail = args.gmail or env("SWARMFORGE_SMTP_GMAIL") or ""
    if gmail:
        gmail = gmail.strip()
        host = args.host or GMAIL_HOST
        user = args.user or gmail
        sender = args.sender or gmail
        if sender.lower() != gmail.lower():
            print(
                f"Note: Gmail sends as {gmail} unless {sender} is set up in Gmail as a "
                "'Send mail as' address.",
                file=sys.stderr,
            )
    else:
        host = args.host or env("SWARMFORGE_SMTP_HOST") or ""
        user = args.user if args.user is not None else env("SWARMFORGE_SMTP_USER", "")
        sender = args.sender or env("SWARMFORGE_SMTP_SENDER") or ""
        if not host or not sender:
            raise SmtpSetupError("give --gmail, or --host and --sender")
    if ":" not in host.rsplit("]", 1)[-1]:
        raise SmtpSetupError(f"the host needs a port, like {host}:587")
    password = read_password(args.password_file, bool(gmail)) if user else ""
    return SmtpSettings(
        host=host,
        user=user or "",
        password=password,
        sender_address=sender,
        sender_name=args.sender_name or env("SWARMFORGE_SMTP_SENDER_NAME") or DEFAULT_SENDER_NAME,
        reply_to=args.reply_to or env("SWARMFORGE_SMTP_REPLY_TO") or "",
        tls=not args.no_tls and _env_bool("SWARMFORGE_SMTP_TLS", True),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--gmail", help="a Gmail address: login and sender, smtp.gmail.com")
    parser.add_argument("--host", help="SMTP server with port (host:port)")
    parser.add_argument("--user", help="SMTP login (empty: no login)")
    parser.add_argument("--sender", help="the From address")
    parser.add_argument("--sender-name", help=f"the From name (default {DEFAULT_SENDER_NAME!r})")
    parser.add_argument("--reply-to", help="a Reply-To address")
    parser.add_argument("--no-tls", action="store_true", help="plain SMTP (a local relay only)")
    parser.add_argument("--password-file", help="file holding only the mail password")
    parser.add_argument("--test-to", help="send a test email here before activating")
    parser.add_argument("--disable", action="store_true", help="turn the provider off")
    args = parser.parse_args(argv)

    pat = os.environ.get("ZITADEL_SEED_PAT")
    if not pat:
        print("ZITADEL_SEED_PAT is required — see this script's module docstring", file=sys.stderr)
        return 1
    try:
        if args.disable:
            disable(Zitadel(pat))
            return 0
        settings = settings_from_args(args)
        test_to = args.test_to or os.environ.get("SWARMFORGE_SMTP_TEST_TO") or None
        ensure(Zitadel(pat, (settings.password,)), settings, test_to)
    except SmtpSetupError as exc:
        print(f"Email setup failed: {exc}", file=sys.stderr)
        return 1
    except httpx.HTTPError as exc:
        print(f"Email setup failed: can't reach Zitadel at {_base_url()}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
