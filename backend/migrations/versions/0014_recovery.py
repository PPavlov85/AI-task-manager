"""Persist recovery ownership and append-only application decisions."""

from alembic import op

revision = "0014"
down_revision = "0013"


def upgrade() -> None:
    op.execute("""
    ALTER TABLE ticket_runs ADD COLUMN runner_token text UNIQUE,
        ADD COLUMN checkout_marker text UNIQUE, ADD COLUMN archived_at timestamptz;
    CREATE TABLE recovery_log (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        project_id bigint NOT NULL REFERENCES projects,
        run_id bigint REFERENCES ticket_runs,
        revision integer,
        workflow_version bigint,
        decision text NOT NULL,
        prior_state text,
        reason text,
        head text,
        invocation bigint REFERENCES role_invocations,
        amount numeric,
        recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    """)


def downgrade() -> None:
    op.execute("""
    DROP TABLE recovery_log;
    ALTER TABLE ticket_runs DROP COLUMN runner_token,DROP COLUMN checkout_marker,DROP COLUMN archived_at;
    """)
