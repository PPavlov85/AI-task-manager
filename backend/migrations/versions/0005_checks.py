"""Add provenance for registry checks. Historical fixture rows have no provenance."""

from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE checks
            ADD COLUMN check_id text,
            ADD COLUMN image_digest text,
            ADD COLUMN output_digest text,
            ADD COLUMN outcome text,
            ADD CONSTRAINT check_provenance CHECK (
                num_nonnulls(check_id,image_digest,output_digest,outcome) = 0 OR
                (num_nonnulls(check_id,image_digest,output_digest,outcome) = 4
                 AND image_digest ~ '^sha256:[0-9a-f]{64}$'
                 AND output_digest ~ '^[0-9a-f]{64}$'
                 AND outcome IN ('passed','failed','timeout','infrastructure')
                 AND (outcome='passed') = (exit_code=0)
                 AND (outcome='timeout') = timed_out))
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE checks DROP CONSTRAINT check_provenance,
            DROP COLUMN outcome, DROP COLUMN output_digest,
            DROP COLUMN image_digest, DROP COLUMN check_id
    """)
