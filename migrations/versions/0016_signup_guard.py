"""sign-up protection: attempts (for limits and cleanup) and spent challenges

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-19

Sign-up (app/api/signup.py) is guarded by a proof-of-work challenge,
limits per address, email and domain, a block list of throwaway email
domains, and the removal of sign-ups nobody finished within a day
(app/api/signup_guard.py). No email address is stored: an HMAC of it.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | Sequence[str] | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "signup_attempts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("email_hash", sa.String(64), nullable=False),
        sa.Column("domain", sa.String(255), nullable=False),
        sa.Column("ip_hash", sa.String(64), nullable=True),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("user_id", sa.String(255), nullable=True),
        sa.Column("org_id", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_signup_attempts_created_at", "signup_attempts", ["created_at"])
    op.create_index("ix_signup_attempts_email_hash", "signup_attempts", ["email_hash"])
    op.create_index("ix_signup_attempts_domain", "signup_attempts", ["domain"])
    op.create_table(
        "used_signup_challenges",
        sa.Column("challenge", sa.String(64), primary_key=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("used_signup_challenges")
    op.drop_index("ix_signup_attempts_domain", table_name="signup_attempts")
    op.drop_index("ix_signup_attempts_email_hash", table_name="signup_attempts")
    op.drop_index("ix_signup_attempts_created_at", table_name="signup_attempts")
    op.drop_table("signup_attempts")
