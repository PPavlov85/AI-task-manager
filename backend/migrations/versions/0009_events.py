"""Transactional status notifications for all job producers."""

from alembic import op

revision = "0009"
down_revision = "0008"


def upgrade() -> None:
    op.execute("""
    ALTER TABLE provider_usage ADD COLUMN retries integer NOT NULL DEFAULT 0 CHECK(retries>=0);
    CREATE INDEX project_stream ON events(project_id,sequence);
    CREATE VIEW job_status AS
        SELECT project_id,'publication-'||revision AS job_id,revision,NULL::bigint AS run_id,
            state,0::bigint AS retries,NULL::text AS reason FROM publication_jobs
        UNION ALL
        SELECT project_id,'run-'||id,revision,id,state,corrections,reason FROM ticket_runs
        UNION ALL
        SELECT r.project_id,'worker-'||j.id,r.revision,r.id,j.state,
            greatest(j.generation-1,0),CASE WHEN j.pause_reason IS NOT NULL THEN 'worker_paused' END
            FROM jobs j JOIN ticket_runs r ON r.id=j.run_id;

    CREATE FUNCTION notify_progress() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        p bigint;
        job text;
        summary jsonb;
        category text := 'job';
    BEGIN
        IF TG_TABLE_NAME='provider_usage' THEN
            p:=NEW.project_id;
            category:='usage';
            summary:=jsonb_build_object('role',NEW.role,'revision',NEW.revision,'run_id',NEW.run_id,
                'input_tokens',NEW.input_tokens,'output_tokens',NEW.output_tokens,
                'cost_usd',NEW.cost_usd::text,'elapsed_ms',NEW.elapsed_ms,'retries',NEW.retries);
        ELSE
            IF TG_TABLE_NAME='jobs' THEN
                SELECT project_id INTO p FROM ticket_runs WHERE id=NEW.run_id;
                job:='worker-'||NEW.id;
            ELSIF TG_TABLE_NAME='ticket_runs' THEN
                p:=NEW.project_id;
                job:='run-'||NEW.id;
            ELSE
                p:=NEW.project_id;
                job:='publication-'||NEW.revision;
            END IF;
            SELECT to_jsonb(s)-'project_id' INTO STRICT summary FROM job_status s
                WHERE s.project_id=p AND s.job_id=job;
        END IF;
        -- Serialize sequence assignment through commit within each project.
        -- Otherwise a later committed event could hide an earlier uncommitted ID.
        PERFORM pg_advisory_xact_lock(-p);
        INSERT INTO events(project_id,kind,payload) VALUES(p,category,summary);
        RETURN NEW;
    END $$;
    CREATE TRIGGER publication_event AFTER INSERT OR UPDATE OF state ON publication_jobs
        FOR EACH ROW EXECUTE FUNCTION notify_progress();
    CREATE TRIGGER worker_event AFTER INSERT OR UPDATE OF state,generation ON jobs
        FOR EACH ROW EXECUTE FUNCTION notify_progress();
    CREATE TRIGGER run_event AFTER INSERT OR UPDATE OF state,reason ON ticket_runs
        FOR EACH ROW EXECUTE FUNCTION notify_progress();
    CREATE TRIGGER usage_event AFTER INSERT ON provider_usage
        FOR EACH ROW EXECUTE FUNCTION notify_progress();
    """)


def downgrade() -> None:
    op.execute("""
    DROP TRIGGER usage_event ON provider_usage;
    DROP TRIGGER run_event ON ticket_runs;
    DROP TRIGGER worker_event ON jobs;
    DROP TRIGGER publication_event ON publication_jobs;
    DROP FUNCTION notify_progress();
    DROP VIEW job_status;
    DROP INDEX project_stream;
    ALTER TABLE provider_usage DROP COLUMN retries
    """)
