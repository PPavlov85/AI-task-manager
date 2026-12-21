"""Project-scoped role settings, Manager conversation and invocation provenance."""

from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE projects ADD COLUMN role_policy jsonb NOT NULL DEFAULT '{}';
        ALTER TABLE tickets ADD COLUMN selected_files jsonb NOT NULL DEFAULT '{}',
            ADD COLUMN decisions jsonb NOT NULL DEFAULT '[]';
        ALTER TABLE ticket_runs ADD COLUMN context_snapshot jsonb;
        CREATE TABLE manager_threads (
            project_id bigint PRIMARY KEY REFERENCES projects,
            turns jsonb NOT NULL DEFAULT '[]'
        );
        CREATE TABLE role_invocations (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            project_id bigint NOT NULL,
            revision integer NOT NULL,
            ticket_id text NOT NULL,
            run_id bigint NOT NULL,
            attempt integer NOT NULL,
            role text NOT NULL CHECK (role IN ('manager','architect','developer','qa')),
            requested_model text NOT NULL,
            actual_model text,
            prompt_version text NOT NULL,
            policy_version text NOT NULL,
            context_digest text NOT NULL,
            tools jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (project_id,revision,ticket_id) REFERENCES tickets,
            FOREIGN KEY (project_id,revision,run_id) REFERENCES ticket_runs(project_id,revision,id),
            FOREIGN KEY (run_id,attempt) REFERENCES attempts(run_id,attempt)
        )
    """)


def downgrade() -> None:
    op.execute("""
        DROP TABLE role_invocations, manager_threads;
        ALTER TABLE ticket_runs DROP COLUMN context_snapshot;
        ALTER TABLE tickets DROP COLUMN selected_files, DROP COLUMN decisions;
        ALTER TABLE projects DROP COLUMN role_policy
    """)
