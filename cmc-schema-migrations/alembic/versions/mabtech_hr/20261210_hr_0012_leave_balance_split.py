"""Split comp-off baseline into weekday/weekend overtime buckets and add parental leave balance.

- hr.leave_balance_baseline: adds nullable overtime_workday_hours, overtime_rest_hours, and
  parental_leave_hours columns, and widens ck_leave_baseline_any_value so any of the five
  baseline fields satisfies the non-empty check.
- hr.leave_balance_adjustment: widens ck_leave_adj_ledger_type to include 'parental_leave'.

Purely additive migration compatible with all existing baseline and adjustment records.
"""

import sqlalchemy as sa
from alembic import op

revision = "hr_0012_leave_balance_split"
down_revision = "hr_0011_oa_sync"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""DO $$ BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
    END $$""")

    op.add_column(
        "leave_balance_baseline",
        sa.Column("overtime_workday_hours", sa.Numeric(8, 2), nullable=True),
        schema="hr",
    )
    op.add_column(
        "leave_balance_baseline",
        sa.Column("overtime_rest_hours", sa.Numeric(8, 2), nullable=True),
        schema="hr",
    )
    op.add_column(
        "leave_balance_baseline",
        sa.Column("parental_leave_hours", sa.Numeric(8, 2), nullable=True),
        schema="hr",
    )
    op.drop_constraint("ck_leave_baseline_any_value", "leave_balance_baseline", schema="hr", type_="check")
    op.create_check_constraint(
        "ck_leave_baseline_any_value",
        "leave_balance_baseline",
        "annual_leave_hours IS NOT NULL "
        "OR comp_off_hours IS NOT NULL "
        "OR overtime_workday_hours IS NOT NULL "
        "OR overtime_rest_hours IS NOT NULL "
        "OR parental_leave_hours IS NOT NULL",
        schema="hr",
    )

    op.drop_constraint("ck_leave_adj_ledger_type", "leave_balance_adjustment", schema="hr", type_="check")
    op.create_check_constraint(
        "ck_leave_adj_ledger_type",
        "leave_balance_adjustment",
        "ledger_type IN ("
        "'annual_leave', 'comp_off', "
        "'overtime_workday', 'overtime_rest', 'overtime_statutory', "
        "'parental_leave', 'personal_leave', 'sick_leave', 'other_leave'"
        ")",
        schema="hr",
    )


def downgrade():
    op.drop_constraint("ck_leave_adj_ledger_type", "leave_balance_adjustment", schema="hr", type_="check")
    op.create_check_constraint(
        "ck_leave_adj_ledger_type",
        "leave_balance_adjustment",
        "ledger_type IN ("
        "'annual_leave', 'comp_off', "
        "'overtime_workday', 'overtime_rest', 'overtime_statutory', "
        "'personal_leave', 'sick_leave', 'other_leave'"
        ")",
        schema="hr",
    )
    op.drop_constraint("ck_leave_baseline_any_value", "leave_balance_baseline", schema="hr", type_="check")
    op.create_check_constraint(
        "ck_leave_baseline_any_value",
        "leave_balance_baseline",
        "annual_leave_hours IS NOT NULL OR comp_off_hours IS NOT NULL",
        schema="hr",
    )
    op.drop_column("leave_balance_baseline", "parental_leave_hours", schema="hr")
    op.drop_column("leave_balance_baseline", "overtime_rest_hours", schema="hr")
    op.drop_column("leave_balance_baseline", "overtime_workday_hours", schema="hr")
