"""Add cross-department schedule delegation and shared schedule drafts.

- hr.employee.schedule_department_id / schedule_department_effective_from: optional
  override decoupling scheduling department from HR/headcount department.
- hr.schedule_delegation_history: append-only history of delegation changes with
  effective_from date so historical schedules and reconciliation stay accurate.
- hr.schedule_draft: per-(department_id, week_start) shared working draft with
  optimistic locking, isolated from formal ScheduleRevision records.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "hr_0015_schedule_enhancements"
down_revision = "hr_0014_nullable_unit_type"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """DO $$ BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
    END $$"""
    )

    op.add_column(
        "employee",
        sa.Column(
            "schedule_department_id",
            sa.BigInteger(),
            sa.ForeignKey("hr.department.id"),
            nullable=True,
        ),
        schema="hr",
    )
    op.add_column(
        "employee",
        sa.Column("schedule_department_effective_from", sa.Date(), nullable=True),
        schema="hr",
    )
    op.create_index(
        "ix_employee_schedule_department_id",
        "employee",
        ["schedule_department_id"],
        schema="hr",
    )

    op.create_table(
        "schedule_delegation_history",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("hr.employee.id"), nullable=False),
        sa.Column("schedule_department_id", sa.BigInteger(), sa.ForeignKey("hr.department.id"), nullable=True),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("actor_name", sa.Text(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        schema="hr",
    )
    op.create_index(
        "ix_schedule_delegation_history_emp",
        "schedule_delegation_history",
        ["employee_id", "effective_from", "id"],
        schema="hr",
    )
    op.execute(
        "CREATE TRIGGER protect_history BEFORE UPDATE OR DELETE ON hr.schedule_delegation_history "
        "FOR EACH ROW EXECUTE FUNCTION hr.reject_history_mutation()"
    )
    op.execute("REVOKE ALL ON hr.schedule_delegation_history FROM PUBLIC")
    op.execute("GRANT SELECT, INSERT ON hr.schedule_delegation_history TO mabtech_hr_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE hr.schedule_delegation_history_id_seq TO mabtech_hr_app")

    op.create_table(
        "schedule_draft",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("department_id", sa.BigInteger(), sa.ForeignKey("hr.department.id"), nullable=False),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("based_on_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("draft_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("updated_by", sa.Text(), nullable=False),
        sa.Column("updated_by_name", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("department_id", "week_start", name="uq_schedule_draft_dept_week"),
        sa.CheckConstraint(
            "extract(isodow from week_start) = 1 AND based_on_version >= 0 "
            "AND draft_version > 0 AND jsonb_typeof(payload) = 'object'",
            name="ck_schedule_draft_valid",
        ),
        schema="hr",
    )
    op.execute("REVOKE ALL ON hr.schedule_draft FROM PUBLIC")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON hr.schedule_draft TO mabtech_hr_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE hr.schedule_draft_id_seq TO mabtech_hr_app")


def downgrade() -> None:
    raise RuntimeError("排班托管历史不可自动删除；回退需另行确认恢复方案")
