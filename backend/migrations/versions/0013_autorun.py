"""Explicit project enrollment and durable worker accounting."""

from alembic import op

revision = "0013"
down_revision = "0012"


def upgrade() -> None:
    op.execute("""
    CREATE TABLE worker_limits (
        project_id bigint PRIMARY KEY REFERENCES projects,
        request_limit integer NOT NULL CHECK(request_limit>0),
        tool_limit integer NOT NULL CHECK(tool_limit>0),
        seconds_limit integer NOT NULL CHECK(seconds_limit>0),
        requests integer NOT NULL DEFAULT 0,
        tools integer NOT NULL DEFAULT 0,
        elapsed numeric NOT NULL DEFAULT 0,
        started timestamptz,
        served timestamptz,
        pending bigint REFERENCES role_invocations,
        stopped text,
        feedback text
    );
    CREATE TABLE worker_summaries (
        project_id bigint, revision integer,
        PRIMARY KEY(project_id,revision),
        FOREIGN KEY(project_id,revision) REFERENCES plan_revisions
    );
    ALTER TABLE provider_usage ADD COLUMN worker_invocation bigint UNIQUE REFERENCES role_invocations;
    """)


def downgrade() -> None:
    op.execute("""
    ALTER TABLE provider_usage DROP COLUMN worker_invocation;
    DROP TABLE worker_summaries,worker_limits;
    """)
