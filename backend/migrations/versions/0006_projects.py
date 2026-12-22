"""Version project settings and retain results including pre-registration commands."""

from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade() -> None:
    op.execute("""
    ALTER TABLE projects ADD COLUMN version bigint NOT NULL DEFAULT 1;
    CREATE TABLE project_requests (
        request_key text PRIMARY KEY,
        digest text NOT NULL,
        result jsonb NOT NULL
    );
    """)


def downgrade() -> None:
    op.execute("""
    DROP TABLE project_requests;
    ALTER TABLE projects DROP COLUMN version;
    """)
