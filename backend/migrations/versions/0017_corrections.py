"""Three automatic corrections and a single explicitly directed recovery."""

from alembic import op

revision = "0017"
down_revision = "0016"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE attempts DROP CONSTRAINT attempts_attempt_check,
            ADD CONSTRAINT attempts_attempt_check CHECK (attempt BETWEEN 1 AND 5);
        ALTER TABLE ticket_runs DROP CONSTRAINT ticket_runs_corrections_check,
            ADD COLUMN escalation jsonb,
            ADD CONSTRAINT ticket_runs_corrections_check CHECK (
              corrections BETWEEN 0 AND 3 OR
              (corrections=4 AND coalesce(escalation->>'decision','')='repair'));
    """)


def downgrade() -> None:
    # A downgrade with later attempts must fail rather than discard evidence.
    op.execute("""
        ALTER TABLE ticket_runs DROP CONSTRAINT ticket_runs_corrections_check,
            ADD CONSTRAINT ticket_runs_corrections_check CHECK (corrections IN (0,1)),
            DROP COLUMN escalation;
        ALTER TABLE attempts DROP CONSTRAINT attempts_attempt_check,
            ADD CONSTRAINT attempts_attempt_check CHECK (attempt IN (1,2));
    """)
