"""Add hr.department_leader table to support multiple leaders/VPs per org unit.

- Preserves existing hr.department.leader_employee_id as the primary leader.
- hr.department_leader stores additional co-leaders / overseeing VPs (分管领导/协管负责人)
  so a segment or department can be led by both a Director and an overseeing VP simultaneously.
- Non-destructive additive migration; grants SELECT, INSERT, DELETE to mabtech_hr_app.
"""

import sqlalchemy as sa
from alembic import op

revision = "hr_0008_org_multi_leaders"
down_revision = "hr_0007_department_groups"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""DO $$ BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
    END $$""")
    op.create_table(
        "department_leader",
        sa.Column(
            "department_id",
            sa.BigInteger(),
            sa.ForeignKey("hr.department.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("hr.employee.id"), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        schema="hr",
    )
    op.create_index(
        "ix_department_leader_employee_id",
        "department_leader",
        ["employee_id"],
        schema="hr",
    )
    op.execute("REVOKE ALL ON hr.department_leader FROM PUBLIC")
    op.execute("GRANT SELECT, INSERT, DELETE ON hr.department_leader TO mabtech_hr_app")


def downgrade():
    op.execute("""DO $$ BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
    END $$""")
    op.drop_index("ix_department_leader_employee_id", table_name="department_leader", schema="hr")
    op.drop_table("department_leader", schema="hr")
