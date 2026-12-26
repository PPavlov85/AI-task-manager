"""Store the reviewed technical design with the immutable plan revision."""

from alembic import op

revision = "0016"
down_revision = "0015"


def upgrade() -> None:
    op.execute("ALTER TABLE plan_revisions ADD COLUMN architecture jsonb")


def downgrade() -> None:
    op.execute("ALTER TABLE plan_revisions DROP COLUMN architecture")
