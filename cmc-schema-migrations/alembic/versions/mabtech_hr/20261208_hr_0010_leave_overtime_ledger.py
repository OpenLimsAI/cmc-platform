"""Add append-only leave/overtime balance baseline and manual adjustment tables.

- hr.leave_balance_baseline: per-employee opening balance snapshot (as_of_date, annual_leave_hours,
  comp_off_hours) with linear supersedes_id chain and append-only protect_history trigger.
- hr.leave_balance_adjustment: per-employee HR manual adjustment ledger entries (delta_hours,
  ledger_type, effective_date, reason_type, note) with append-only protect_history trigger.

Non-destructive additive migration; derived balances and period summaries are computed dynamically
from baseline + submitted schedule revisions (dates > as_of_date) + adjustments.
"""

import sqlalchemy as sa
from alembic import op

revision = "hr_0010_leave_overtime_ledger"
down_revision = "hr_0009_statutory_holiday"
branch_labels = None
depends_on = None

APPEND_ONLY = ("leave_balance_baseline", "leave_balance_adjustment")


def actor_columns():
    return [
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("actor_name", sa.Text(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    ]


def upgrade():
    op.execute("""DO $$ BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
    END $$""")

    op.create_table(
        "leave_balance_baseline",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("hr.employee.id"), nullable=False),
        sa.Column("as_of_date", sa.Date(), nullable=False),
        sa.Column("annual_leave_hours", sa.Numeric(8, 2), nullable=True),
        sa.Column("comp_off_hours", sa.Numeric(8, 2), nullable=True),
        sa.Column("supersedes_id", sa.BigInteger(), sa.ForeignKey("hr.leave_balance_baseline.id"), nullable=True),
        sa.Column("source", sa.Text(), nullable=False, server_default=sa.text("'manual'")),
        sa.Column("note", sa.Text(), nullable=False, server_default=sa.text("''")),
        *actor_columns(),
        sa.CheckConstraint(
            "annual_leave_hours IS NOT NULL OR comp_off_hours IS NOT NULL",
            name="ck_leave_baseline_any_value",
        ),
        sa.CheckConstraint("source IN ('manual', 'excel_import')", name="ck_leave_baseline_source"),
        schema="hr",
    )
    op.create_index(
        "ix_hr_leave_baseline_emp",
        "leave_balance_baseline",
        ["employee_id", "id"],
        schema="hr",
    )
    op.create_index(
        "uq_hr_leave_baseline_supersedes",
        "leave_balance_baseline",
        ["supersedes_id"],
        unique=True,
        schema="hr",
        postgresql_where=sa.text("supersedes_id IS NOT NULL"),
    )

    op.create_table(
        "leave_balance_adjustment",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("hr.employee.id"), nullable=False),
        sa.Column("ledger_type", sa.Text(), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("delta_hours", sa.Numeric(8, 2), nullable=False),
        sa.Column("reason_type", sa.Text(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        *actor_columns(),
        sa.CheckConstraint(
            "ledger_type IN ("
            "'annual_leave', 'comp_off', "
            "'overtime_workday', 'overtime_rest', 'overtime_statutory', "
            "'personal_leave', 'sick_leave', 'other_leave'"
            ")",
            name="ck_leave_adj_ledger_type",
        ),
        sa.CheckConstraint("delta_hours <> 0", name="ck_leave_adj_nonzero"),
        sa.CheckConstraint(
            "reason_type IN ("
            "'payroll_settlement', 'annual_grant', 'new_hire_grant', "
            "'expiry_clear', 'manual_correction'"
            ")",
            name="ck_leave_adj_reason_type",
        ),
        sa.CheckConstraint("length(btrim(note)) > 0", name="ck_leave_adj_note_required"),
        schema="hr",
    )
    op.create_index(
        "ix_hr_leave_adj_emp_date",
        "leave_balance_adjustment",
        ["employee_id", "effective_date", "id"],
        schema="hr",
    )
    op.create_index(
        "ix_hr_leave_adj_date",
        "leave_balance_adjustment",
        ["effective_date"],
        schema="hr",
    )

    for table in APPEND_ONLY:
        op.execute(
            f"CREATE TRIGGER protect_history BEFORE UPDATE OR DELETE ON hr.{table}"
            " FOR EACH ROW EXECUTE FUNCTION hr.reject_history_mutation()"
        )

    tables = ", ".join(f"hr.{t}" for t in APPEND_ONLY)
    op.execute(f"REVOKE ALL ON {tables} FROM PUBLIC")
    op.execute(f"GRANT SELECT, INSERT ON {tables} TO mabtech_hr_app")
    op.execute(
        "GRANT USAGE, SELECT ON SEQUENCE "
        "hr.leave_balance_baseline_id_seq, hr.leave_balance_adjustment_id_seq "
        "TO mabtech_hr_app"
    )


def downgrade():
    raise RuntimeError("假期与加班台账历史（期初基线与微调流水）不可自动删除；回退需另行确认恢复方案")
