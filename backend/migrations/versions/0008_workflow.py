"""Persist ticket workflow guards and recovery checkpoints."""

from alembic import op

revision = "0008"
down_revision = "0007"


def upgrade() -> None:
    op.execute("""
    ALTER TABLE role_invocations ADD COLUMN workflow_version bigint NOT NULL DEFAULT 0;
    ALTER TABLE tickets ADD COLUMN board_item_id text;
    ALTER TABLE ticket_runs
        ADD COLUMN workflow_version bigint NOT NULL DEFAULT 0,
        ADD COLUMN corrections smallint NOT NULL DEFAULT 0 CHECK (corrections IN (0,1)),
        ADD COLUMN required_checks text[] NOT NULL DEFAULT '{}',
        ADD COLUMN target_branch text,
        ADD COLUMN reason text,
        ADD COLUMN resume_state text,
        ADD COLUMN approved_sha text,
        ADD COLUMN check_floor bigint NOT NULL DEFAULT 0;
    """)


def downgrade() -> None:
    op.execute("""
    ALTER TABLE ticket_runs DROP COLUMN workflow_version,DROP COLUMN corrections,
        DROP COLUMN required_checks,DROP COLUMN target_branch,DROP COLUMN reason,
        DROP COLUMN resume_state,DROP COLUMN approved_sha,DROP COLUMN check_floor;
    ALTER TABLE role_invocations DROP COLUMN workflow_version;
    ALTER TABLE tickets DROP COLUMN board_item_id
    """)
