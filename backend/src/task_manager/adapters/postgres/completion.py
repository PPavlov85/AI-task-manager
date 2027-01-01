"""Match the current plan to confirmed work, including its prerequisite scope."""

# Use the most recent merge per ticket on this target. Returning to an older
# specification after a different merge is new work, not a completed ticket.
COMPLETION = """
WITH RECURSIVE scope AS (
    SELECT t.*, ARRAY(SELECT d.requires FROM dependencies d
        WHERE (d.project_id,d.revision,d.ticket_id)=(t.project_id,t.revision,t.ticket_id)
        ORDER BY d.requires) AS deps
    FROM tickets t WHERE t.project_id=:p
), current_plan AS (
    SELECT * FROM scope WHERE revision=(SELECT max(revision) FROM plan_revisions WHERE project_id=:p)
), latest_merge AS (
    SELECT DISTINCT ON (s.ticket_id) s.*,r.released_at,r.pr_number
    FROM scope s JOIN ticket_runs r USING(project_id,revision,ticket_id)
    JOIN projects p ON p.id=r.project_id
    WHERE r.state='merged' AND r.released_at IS NOT NULL AND r.target_branch=p.target_branch
    ORDER BY s.ticket_id,r.released_at DESC,r.id DESC
), changed(ticket_id) AS (
    SELECT t.ticket_id FROM current_plan t LEFT JOIN latest_merge m USING(ticket_id)
    WHERE m.ticket_id IS NULL OR (t.description,t.acceptance_criteria,t.deps)
        IS DISTINCT FROM (m.description,m.acceptance_criteria,m.deps)
       OR EXISTS (SELECT FROM latest_merge parent
           WHERE parent.ticket_id=ANY(t.deps) AND parent.revision>m.revision)
    UNION
    SELECT t.ticket_id FROM current_plan t JOIN changed c ON c.ticket_id=ANY(t.deps)
), completed AS (
    SELECT m.* FROM latest_merge m JOIN current_plan t USING(ticket_id)
    WHERE NOT EXISTS (SELECT FROM changed c WHERE c.ticket_id=t.ticket_id)
)
"""
