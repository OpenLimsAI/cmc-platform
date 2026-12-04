"""Add optional work_hour_system column to hr.employee.

Supported values:
- standard: 标准工时 (default behavior when NULL)
- flexible: 不定时工时 (exempt from scheduling and punch reconciliation)
- comprehensive: 综合工时 (W day shift 07:30-20:00, Y night shift 19:30-next 08:00)
- postgraduate: 研究生工时 (workday 08:30-21:00, weekend 09:30-17:00)

Non-destructive additive migration; existing rows keep work_hour_system = NULL.
"""

import sqlalchemy as sa
from alembic import op

revision = "hr_0006_work_hour_system"
down_revision = "hr_0005_postgraduate"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""DO $$ BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
    END $$""")
    op.add_column("employee", sa.Column("work_hour_system", sa.Text(), nullable=True), schema="hr")
    op.create_check_constraint(
        "ck_employee_work_hour_system",
        "employee",
        "work_hour_system IS NULL OR work_hour_system IN ('standard','flexible','comprehensive','postgraduate')",
        schema="hr",
    )


def downgrade():
    op.execute("""DO $$ BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
    END $$""")
    op.drop_constraint("ck_employee_work_hour_system", "employee", schema="hr", type_="check")
    op.drop_column("employee", "work_hour_system", schema="hr")
