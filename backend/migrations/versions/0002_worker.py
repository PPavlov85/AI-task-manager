"""Track worker dispatch intent and recovery state."""

from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE jobs ADD COLUMN kind text NOT NULL DEFAULT 'unconfigured',
            ADD COLUMN operation_id text UNIQUE REFERENCES external_operations,
            ADD COLUMN pause_reason text;
        CREATE INDEX runnable_jobs ON jobs (available_at, id) WHERE state = 'queued';
        CREATE INDEX expired_jobs ON jobs (lease_until) WHERE state = 'running';
    """)


def downgrade() -> None:
    op.execute("""
        DROP INDEX expired_jobs, runnable_jobs;
        ALTER TABLE jobs DROP COLUMN pause_reason, DROP COLUMN operation_id, DROP COLUMN kind
    """)
