"""Reserve a dedicated checkout for each ticket run."""

from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE ticket_runs
            ADD COLUMN checkout_path text UNIQUE,
            ADD COLUMN feature_branch text UNIQUE,
            ADD CONSTRAINT checkout_identity CHECK (
                (checkout_path IS NULL AND feature_branch IS NULL) OR
                (checkout_path IS NOT NULL AND feature_branch IS NOT NULL AND base_sha IS NOT NULL)
            )
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE ticket_runs DROP CONSTRAINT checkout_identity,
            DROP COLUMN checkout_path, DROP COLUMN feature_branch
    """)
