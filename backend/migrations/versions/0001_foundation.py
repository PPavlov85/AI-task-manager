"""Persist ticket history, work ownership and external evidence."""

from alembic import op

revision = "0001"
down_revision = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE projects (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        repository_id bigint NOT NULL UNIQUE,
        target_branch text NOT NULL,
        board_id text,
        models jsonb NOT NULL DEFAULT '{}',
        merge_mode text NOT NULL DEFAULT 'manual'
    );
    CREATE TABLE plan_revisions (
        project_id bigint REFERENCES projects,
        revision integer CHECK (revision > 0),
        created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id, revision)
    );
    CREATE TABLE tickets (
        project_id bigint,
        revision integer,
        ticket_id text,
        position integer NOT NULL CHECK (position > 0),
        description text NOT NULL,
        acceptance_criteria jsonb NOT NULL,
        issue_id bigint,
        PRIMARY KEY (project_id, revision, ticket_id),
        UNIQUE (project_id, revision, position),
        FOREIGN KEY (project_id, revision) REFERENCES plan_revisions
    );
    CREATE TABLE dependencies (
        project_id bigint,
        revision integer,
        ticket_id text,
        requires text,
        PRIMARY KEY (project_id, revision, ticket_id, requires),
        CHECK (ticket_id <> requires),
        FOREIGN KEY (project_id, revision, ticket_id) REFERENCES tickets,
        FOREIGN KEY (project_id, revision, requires) REFERENCES tickets
    );
    CREATE TABLE commands (
        project_id bigint REFERENCES projects,
        command_key text,
        payload_hash text NOT NULL,
        result jsonb,
        PRIMARY KEY (project_id, command_key)
    );
    CREATE TABLE ticket_runs (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        project_id bigint NOT NULL,
        revision integer NOT NULL,
        ticket_id text NOT NULL,
        state text NOT NULL,
        base_sha text,
        pr_number integer,
        released_at timestamptz,
        FOREIGN KEY (project_id, revision, ticket_id) REFERENCES tickets,
        UNIQUE (project_id, revision, id)
    );
    CREATE UNIQUE INDEX one_active_ticket_per_project
        ON ticket_runs (project_id) WHERE released_at IS NULL;
    CREATE TABLE approvals (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        project_id bigint NOT NULL,
        revision integer NOT NULL,
        run_id bigint,
        head_sha text,
        approved boolean NOT NULL,
        decided_at timestamptz NOT NULL DEFAULT now(),
        CHECK ((run_id IS NULL) = (head_sha IS NULL)),
        FOREIGN KEY (project_id, revision) REFERENCES plan_revisions,
        FOREIGN KEY (project_id, revision, run_id) REFERENCES ticket_runs(project_id, revision, id)
    );
    CREATE TABLE jobs (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        run_id bigint NOT NULL REFERENCES ticket_runs,
        state text NOT NULL DEFAULT 'queued',
        available_at timestamptz NOT NULL DEFAULT now(),
        lease_owner text,
        lease_until timestamptz,
        generation bigint NOT NULL DEFAULT 0
    );
    CREATE TABLE attempts (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        run_id bigint NOT NULL REFERENCES ticket_runs,
        attempt integer NOT NULL CHECK (attempt IN (1,2)),
        candidate_sha text,
        UNIQUE (run_id, attempt),
        UNIQUE (id, candidate_sha)
    );
    CREATE TABLE checks (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        attempt_id bigint NOT NULL,
        candidate_sha text NOT NULL,
        exit_code integer NOT NULL,
        output text NOT NULL,
        timed_out boolean NOT NULL DEFAULT false,
        FOREIGN KEY (attempt_id, candidate_sha) REFERENCES attempts(id, candidate_sha)
    );
    CREATE TABLE reviews (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        attempt_id bigint NOT NULL,
        candidate_sha text NOT NULL,
        verdict text NOT NULL CHECK (verdict IN ('accept','reject')),
        evidence jsonb NOT NULL,
        FOREIGN KEY (attempt_id, candidate_sha) REFERENCES attempts(id, candidate_sha)
    );
    CREATE TABLE provider_usage (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        project_id bigint NOT NULL REFERENCES projects,
        revision integer,
        run_id bigint,
        role text NOT NULL,
        model text NOT NULL,
        request_id text,
        input_tokens integer,
        output_tokens integer,
        cost_usd numeric CHECK (cost_usd >= 0),
        elapsed_ms integer NOT NULL,
        CHECK (run_id IS NULL OR revision IS NOT NULL),
        FOREIGN KEY (project_id, revision) REFERENCES plan_revisions,
        FOREIGN KEY (project_id, revision, run_id) REFERENCES ticket_runs(project_id, revision, id)
    );
    CREATE TABLE events (
        sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        project_id bigint NOT NULL REFERENCES projects,
        kind text NOT NULL,
        payload jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE TABLE external_operations (
        operation_id text PRIMARY KEY,
        project_id bigint NOT NULL REFERENCES projects,
        operation_key text NOT NULL,
        state text NOT NULL,
        result jsonb,
        UNIQUE (project_id, operation_key)
    )
    """)


def downgrade() -> None:
    op.execute("""
        DROP TABLE external_operations, events, provider_usage, reviews, checks,
            attempts, jobs, approvals, ticket_runs, commands, dependencies, tickets,
            plan_revisions, projects
    """)
