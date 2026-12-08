"""Add OA read-only sync tables and schedule week source tracking.

- hr.oa_department_setting: per-department OA auto-schedule toggle, start date, default shift window,
  and trip partner inclusion flag.
- hr.oa_sync_run: audit log of every scheduled (04:00 / 12:00) or manual OA sync execution, including
  skipped manually-edited weeks so the UI can alert users without overwriting manual schedules.
- hr.oa_record: idempotent read-only mirror of archived OA leave / cancel-leave / overtime / local
  outing / business trip requests, traceable to source_table, workflow_id, request_id, and sync run.
- hr.schedule_week.source_mode ('manual' | 'oa_auto') & last_oa_sync_run_id: existing rows default
  to 'manual' so OA sync never overwrites historical manual schedules.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "hr_0011_oa_sync"
down_revision = "hr_0010_leave_overtime_ledger"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""DO $$ BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
    END $$""")

    op.create_table(
        "oa_department_setting",
        sa.Column(
            "department_id",
            sa.BigInteger(),
            sa.ForeignKey("hr.department.id"),
            primary_key=True,
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "sync_start_date",
            sa.Date(),
            nullable=False,
            server_default=sa.text("DATE '2026-09-01'"),
        ),
        sa.Column(
            "default_work_start",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'08:30'"),
        ),
        sa.Column(
            "default_work_end",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'17:00'"),
        ),
        sa.Column("include_partner", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("updated_by", sa.Text(), nullable=False),
        sa.Column("updated_by_name", sa.Text(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "default_work_start ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'",
            name="ck_oa_dept_setting_work_start",
        ),
        sa.CheckConstraint(
            "default_work_end ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'",
            name="ck_oa_dept_setting_work_end",
        ),
        schema="hr",
    )

    op.create_table(
        "oa_sync_run",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("trigger_mode", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("date_from", sa.Date(), nullable=False),
        sa.Column("date_to", sa.Date(), nullable=False),
        sa.Column(
            "department_ids",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "fetched_counts",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("generated_weeks", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("updated_weeks", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("unchanged_weeks", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "skipped_manual_weeks",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "unmatched_workcodes",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("error_message", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("actor_name", sa.Text(), nullable=False),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "trigger_mode IN ('scheduled', 'manual')",
            name="ck_oa_sync_run_trigger_mode",
        ),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'failed')",
            name="ck_oa_sync_run_status",
        ),
        schema="hr",
    )
    op.create_index(
        "ix_hr_oa_sync_run_started",
        "oa_sync_run",
        ["started_at"],
        schema="hr",
    )

    op.create_table(
        "oa_record",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("source_table", sa.Text(), nullable=False),
        sa.Column("workflow_id", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.Integer(), nullable=False),
        sa.Column("employee_workcode", sa.Text(), nullable=False),
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("hr.employee.id"), nullable=True),
        sa.Column(
            "participant_role",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'applicant'"),
        ),
        sa.Column("record_kind", sa.Text(), nullable=False),
        sa.Column("subtype", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("start_time", sa.Text(), nullable=True),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("end_time", sa.Text(), nullable=True),
        sa.Column("duration_days", sa.Numeric(8, 2), nullable=True),
        sa.Column("duration_hours", sa.Numeric(8, 2), nullable=True),
        sa.Column("oa_file_no", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("oa_create_date", sa.Date(), nullable=True),
        sa.Column(
            "raw_meta",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "first_sync_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("hr.oa_sync_run.id"),
            nullable=False,
        ),
        sa.Column(
            "last_sync_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("hr.oa_sync_run.id"),
            nullable=False,
        ),
        sa.Column(
            "synced_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "source_table",
            "request_id",
            "employee_workcode",
            "participant_role",
            name="uq_hr_oa_record_identity",
        ),
        sa.CheckConstraint(
            "source_table IN ("
            "'formtable_main_59', 'formtable_main_58', 'formtable_main_61', 'formtable_main_69'"
            ")",
            name="ck_oa_record_source_table",
        ),
        sa.CheckConstraint(
            "participant_role IN ('applicant', 'partner')",
            name="ck_oa_record_participant_role",
        ),
        sa.CheckConstraint(
            "record_kind IN ('leave', 'cancel_leave', 'overtime', 'local_outing', 'business_trip')",
            name="ck_oa_record_kind",
        ),
        schema="hr",
    )
    op.create_index(
        "ix_hr_oa_record_emp_dates",
        "oa_record",
        ["employee_id", "start_date", "end_date"],
        schema="hr",
    )
    op.create_index(
        "ix_hr_oa_record_workcode_dates",
        "oa_record",
        ["employee_workcode", "start_date", "end_date"],
        schema="hr",
    )
    op.create_index(
        "ix_hr_oa_record_kind_start",
        "oa_record",
        ["record_kind", "start_date"],
        schema="hr",
    )

    op.add_column(
        "schedule_week",
        sa.Column("source_mode", sa.Text(), nullable=False, server_default=sa.text("'manual'")),
        schema="hr",
    )
    op.add_column(
        "schedule_week",
        sa.Column(
            "last_oa_sync_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("hr.oa_sync_run.id"),
            nullable=True,
        ),
        schema="hr",
    )
    op.create_check_constraint(
        "ck_schedule_week_source_mode",
        "schedule_week",
        "source_mode IN ('manual', 'oa_auto')",
        schema="hr",
    )

    tables = "hr.oa_department_setting, hr.oa_sync_run, hr.oa_record"
    op.execute(f"REVOKE ALL ON {tables} FROM PUBLIC")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {tables} TO mabtech_hr_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE hr.oa_record_id_seq TO mabtech_hr_app")


def downgrade():
    raise RuntimeError("OA 同步记录与配置不可自动删除；回退需另行确认恢复方案")
