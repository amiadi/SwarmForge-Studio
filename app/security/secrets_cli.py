"""Operator commands for encrypted stored secrets (see app/api/secrets.py).

    python -m app.security.secrets_cli status
    python -m app.security.secrets_cli rotate [--dry-run]

`status` lists the configured keys (by fingerprint, never the key) and,
for every column that holds encrypted values, how many rows are on the
primary key, on an older key, or readable with none of them.

`rotate` re-encrypts every value that isn't on the primary key yet. It's
safe to run again; rows already on the primary key are left alone. A
value no configured key can decrypt is reported and left as it is.

Typical rotation: generate a key, put it first in SWARMFORGE_SECRETS_KEYS
with the old key after it, restart the API and worker, run `rotate`,
check `status` shows nothing left on the old key, then remove the old
key from the list and restart again. docs/security/key-management.md
has the full procedure.
"""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api import secrets
from app.api.models import (
    AlertMail,
    Connection,
    MailAccount,
    ModelCredential,
    RunEvent,
    TurnCheckpoint,
)
from app.integrations.models import IntegrationApp, OAuthState, UserConnection
from app.security.audit import ACTOR_SYSTEM, PLATFORM_ORG, record_event

# (model, primary-key attribute, encrypted column)
ENCRYPTED_COLUMNS: list[tuple[Any, str, str]] = [
    (Connection, "id", "encrypted_secret"),
    (ModelCredential, "id", "encrypted_secret"),
    (MailAccount, "id", "encrypted_secret"),
    (UserConnection, "id", "encrypted_tokens"),
    (IntegrationApp, "provider", "encrypted_secrets"),
    (AlertMail, "id", "encrypted_smtp"),
    (AlertMail, "id", "encrypted_token"),
    (OAuthState, "state_hash", "pending_result"),
    (RunEvent, "id", "encrypted_payload"),
    (TurnCheckpoint, "run_id", "encrypted_state"),
]


@dataclass
class ColumnReport:
    table: str
    column: str
    current: int = 0
    old_key: int = 0
    unreadable: int = 0
    rotated: int = 0
    unreadable_ids: list[str] = field(default_factory=list)


async def scan(
    session_factory: async_sessionmaker[AsyncSession], rotate: bool = False
) -> list[ColumnReport]:
    reports = []
    for model, pk_name, column_name in ENCRYPTED_COLUMNS:
        report = ColumnReport(table=model.__tablename__, column=column_name)
        column = getattr(model, column_name)
        async with session_factory() as session:
            rows = (await session.scalars(select(model).where(column.is_not(None)))).all()
            for row in rows:
                value = getattr(row, column_name)
                if secrets.is_current(value):
                    report.current += 1
                    continue
                try:
                    rotated = secrets.rotate_secret(value)
                except ValueError:
                    report.unreadable += 1
                    report.unreadable_ids.append(str(getattr(row, pk_name)))
                    continue
                report.old_key += 1
                if rotate:
                    setattr(row, column_name, rotated)
                    report.rotated += 1
            if rotate:
                await session.commit()
        reports.append(report)
    return reports


def _print_reports(reports: Sequence[ColumnReport], rotate: bool) -> None:
    fingerprints = secrets.key_fingerprints()
    print(f"keys configured: {len(fingerprints)}")
    for index, fingerprint in enumerate(fingerprints):
        print(f"  {'primary' if index == 0 else 'older  '} {fingerprint}")
    for report in reports:
        line = (
            f"{report.table}.{report.column}: {report.current} on primary, "
            f"{report.old_key} on an older key, {report.unreadable} unreadable"
        )
        if rotate:
            line += f", {report.rotated} re-encrypted"
        print(line)
        if report.unreadable_ids:
            print(f"  unreadable rows: {', '.join(report.unreadable_ids[:20])}")


async def _main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.security.secrets_cli")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="show keys and which key each stored value uses")
    rotate_parser = sub.add_parser("rotate", help="re-encrypt everything under the primary key")
    rotate_parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    from app.api.db import get_session_factory

    factory = get_session_factory()
    do_rotate = args.command == "rotate" and not args.dry_run
    reports = await scan(factory, rotate=do_rotate)
    _print_reports(reports, rotate=do_rotate)
    if do_rotate:
        await record_event(
            org_id=PLATFORM_ORG,
            action="secrets.rotate",
            actor_type=ACTOR_SYSTEM,
            actor_id="secrets_cli",
            resource_type="secrets",
            details={
                "primary_key": secrets.key_fingerprints()[0],
                "rotated": {r.table: r.rotated for r in reports},
                "unreadable": {r.table: r.unreadable for r in reports},
            },
            session_factory=factory,
        )
    return 1 if any(report.unreadable for report in reports) else 0


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(_main(argv))


if __name__ == "__main__":
    sys.exit(main())
