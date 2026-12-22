"""Plan decisions and project-level jobs that precede ticket runs."""

from alembic import op

revision = "0007"
down_revision = "0006"


def upgrade() -> None:
    op.execute("""
    ALTER TABLE plan_revisions ADD COLUMN status text NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft','approved','refused','superseded'));
    UPDATE plan_revisions r SET status='approved' WHERE
        (SELECT approved FROM approvals WHERE project_id=r.project_id AND revision=r.revision
            AND run_id IS NULL ORDER BY id DESC LIMIT 1) IS TRUE;
    CREATE TABLE publication_jobs (
        project_id bigint, revision integer,
        state text NOT NULL DEFAULT 'queued',
        PRIMARY KEY(project_id,revision),
        FOREIGN KEY(project_id,revision) REFERENCES plan_revisions
    );
    CREATE FUNCTION require_approval() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE current_status text;
    BEGIN
        SELECT status INTO current_status FROM plan_revisions
            WHERE project_id=NEW.project_id AND revision=NEW.revision FOR SHARE;
        IF current_status IS DISTINCT FROM 'approved' OR (
            SELECT approved FROM approvals WHERE project_id=NEW.project_id AND revision=NEW.revision
            AND run_id IS NULL ORDER BY id DESC LIMIT 1
        ) IS NOT TRUE THEN
            RAISE EXCEPTION 'Plan approval required' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER approved_publication BEFORE INSERT ON publication_jobs
        FOR EACH ROW EXECUTE FUNCTION require_approval();
    CREATE TRIGGER approved_run BEFORE INSERT ON ticket_runs
        FOR EACH ROW EXECUTE FUNCTION require_approval();
    """)


def downgrade() -> None:
    op.execute("""
    DROP TRIGGER approved_run ON ticket_runs;
    DROP TABLE publication_jobs;
    DROP FUNCTION require_approval();
    ALTER TABLE plan_revisions DROP COLUMN status
    """)
