"""Preserve GitHub identities separately from observed board presentation."""

from alembic import op

revision = "0010"
down_revision = "0009"


def upgrade() -> None:
    op.execute("""
    ALTER TABLE tickets ADD COLUMN issue_number bigint, ADD COLUMN issue_node_id text,
        ADD COLUMN board_status text;
    CREATE UNIQUE INDEX unique_issue_mapping ON tickets(project_id,revision,issue_id)
        WHERE issue_id IS NOT NULL;
    CREATE UNIQUE INDEX unique_card_mapping ON tickets(project_id,revision,board_item_id)
        WHERE board_item_id IS NOT NULL;
    """)


def downgrade() -> None:
    op.execute("""
    DROP INDEX unique_card_mapping,unique_issue_mapping;
    ALTER TABLE tickets DROP COLUMN board_status,DROP COLUMN issue_node_id,DROP COLUMN issue_number;
    """)
