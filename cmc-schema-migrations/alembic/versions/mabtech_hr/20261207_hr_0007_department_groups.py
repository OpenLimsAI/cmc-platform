"""Add department-level internal groups (hr.department_group) and optional employee.group_id.

- hr.department_group belongs to a department (name unique within department, sort_order for display/export ordering).
- hr.employee.group_id references hr.department_group(id) ON DELETE SET NULL; existing rows start NULL (未分组).
- Non-destructive additive migration; preserves existing org tree, headcount, and HR Excel import behavior.
"""

import sqlalchemy as sa
from alembic import op

revision = "hr_0007_department_groups"
down_revision = "hr_0006_work_hour_system"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""DO $$ BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
    END $$""")
    op.create_table(
        "department_group",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("department_id", sa.BigInteger(), sa.ForeignKey("hr.department.id"), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("department_id", "name", name="uq_department_group_dept_name"),
        sa.CheckConstraint("length(btrim(name)) > 0 AND version > 0 AND sort_order >= 0", name="ck_department_group_valid"),
        schema="hr",
    )
    op.create_index(
        "ix_department_group_department_id",
        "department_group",
        ["department_id", "sort_order", "id"],
        schema="hr",
    )
    op.add_column(
        "employee",
        sa.Column(
            "group_id",
            sa.BigInteger(),
            sa.ForeignKey("hr.department_group.id", ondelete="SET NULL"),
            nullable=True,
        ),
        schema="hr",
    )
    op.create_index(
        "ix_employee_department_group",
        "employee",
        ["department_id", "group_id"],
        schema="hr",
    )
    op.execute("REVOKE ALL ON hr.department_group FROM PUBLIC")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON hr.department_group TO mabtech_hr_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE hr.department_group_id_seq TO mabtech_hr_app")


def downgrade():
    op.execute("""DO $$ BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
    END $$""")
    op.drop_index("ix_employee_department_group", table_name="employee", schema="hr")
    op.drop_column("employee", "group_id", schema="hr")
    op.drop_index("ix_department_group_department_id", table_name="department_group", schema="hr")
    op.drop_table("department_group", schema="hr")
