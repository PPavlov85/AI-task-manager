"""Role-specific generation options and safe completion metadata."""

from alembic import op

revision = "0018"
down_revision = "0017"


def upgrade() -> None:
    op.execute("""
    ALTER TABLE projects ADD COLUMN generation jsonb NOT NULL DEFAULT '{}';
    ALTER TABLE role_invocations ADD COLUMN finish_reason text, ADD COLUMN reasoning_tokens integer;
    """)


def downgrade() -> None:
    op.execute("""
    ALTER TABLE role_invocations DROP COLUMN finish_reason, DROP COLUMN reasoning_tokens;
    ALTER TABLE projects DROP COLUMN generation;
    """)
