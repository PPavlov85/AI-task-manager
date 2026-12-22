"""Owner-facing project settings."""

from alembic import op

revision = "0011"
down_revision = "0010"


def upgrade() -> None:
    op.execute("""
    ALTER TABLE projects ADD COLUMN github jsonb,
        ADD COLUMN spending_cents integer NOT NULL DEFAULT 0 CHECK(spending_cents>=0)
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE projects DROP COLUMN github, DROP COLUMN spending_cents")
