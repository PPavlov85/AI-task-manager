"""Retain sanitized failure codes for worker requests."""

from alembic import op

revision = "0015"
down_revision = "0014"


def upgrade() -> None:
    op.execute("ALTER TABLE role_invocations ADD COLUMN failure_code text")


def downgrade() -> None:
    op.execute("ALTER TABLE role_invocations DROP COLUMN failure_code")
