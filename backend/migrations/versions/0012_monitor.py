"""Store only aggregate counts from the validated candidate diff."""

from alembic import op

revision = "0012"
down_revision = "0011"


def upgrade() -> None:
    op.execute("ALTER TABLE attempts ADD COLUMN diff_summary jsonb")


def downgrade() -> None:
    op.execute("ALTER TABLE attempts DROP COLUMN diff_summary")
