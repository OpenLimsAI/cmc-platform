"""Add is_archived flag to hr.department so retired empty departments can be hidden while preserving audit/history FKs.

Purely additive non-destructive migration; existing departments default to is_archived = false.
"""

import sqlalchemy as sa
from alembic import op

revision = "hr_0013_department_archive"
down_revision = "hr_0012_leave_balance_split"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""DO $$ BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
    END $$""")

    op.add_column(
        "department",
        sa.Column("is_archived", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        schema="hr",
    )


def downgrade():
    op.drop_column("department", "is_archived", schema="hr")
