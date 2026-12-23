"""Add MySQL attendance punch auto-sync run tracking and extend punch_import formats.

- Extends hr.punch_import report_format check constraint to accept 'mysql_sync'
  alongside 'monthly' and 'daily'.
- Creates hr.punch_sync_run to record scheduled and manual MySQL read-only sync
  executions, high-watermarks, coverage windows, and unresolved source accounts.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "hr_0016_punch_auto_sync"
down_revision = "hr_0015_schedule_enhancements"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """DO $$ BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
    END $$"""
    )

    op.execute(
        """DO $$
        DECLARE
          cname text;
        BEGIN
          FOR cname IN
            SELECT con.conname
            FROM pg_constraint con
            JOIN pg_class rel ON rel.oid = con.conrelid
            JOIN pg_namespace nsp ON nsp.oid = rel.relnamespace
            WHERE nsp.nspname = 'hr'
              AND rel.relname = 'punch_import'
              AND con.contype = 'c'
              AND pg_get_constraintdef(con.oid) LIKE '%report_format%'
          LOOP
            EXECUTE format('ALTER TABLE hr.punch_import DROP CONSTRAINT %I', cname);
          END LOOP;
        END $$"""
    )
    op.create_check_constraint(
        "ck_punch_import_report_format",
        "punch_import",
        "report_format IN ('monthly', 'daily', 'mysql_sync')",
        schema="hr",
    )

    op.create_table(
        "punch_sync_run",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("trigger_mode", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("source_label", sa.Text(), nullable=False, server_default=sa.text("'mysql:attendance'")),
        sa.Column("window_start", sa.Date(), nullable=False),
        sa.Column("window_end", sa.Date(), nullable=False),
        sa.Column("coverage_start", sa.Date(), nullable=True),
        sa.Column("coverage_end", sa.Date(), nullable=True),
        sa.Column("watermark_checkin_ts", sa.BigInteger(), nullable=True),
        sa.Column("watermark_update_ts", sa.BigInteger(), nullable=True),
        sa.Column("fetched_raw_rows", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("fetched_users", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("aggregated_days", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("inserted_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("superseded_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("duplicate_skipped_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("ignored_skipped_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("unresolved_accounts_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "unresolved_accounts",
            pg.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "punch_import_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("hr.punch_import.id"),
            nullable=True,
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
            name="ck_punch_sync_run_trigger",
        ),
        sa.CheckConstraint(
            "status IN ('running', 'success', 'failed')",
            name="ck_punch_sync_run_status",
        ),
        sa.CheckConstraint(
            "window_end >= window_start",
            name="ck_punch_sync_run_window",
        ),
        sa.CheckConstraint(
            "coverage_start IS NULL OR coverage_end IS NULL OR coverage_end >= coverage_start",
            name="ck_punch_sync_run_coverage",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(unresolved_accounts) = 'array'",
            name="ck_punch_sync_run_unresolved_array",
        ),
        schema="hr",
    )
    op.create_index(
        "ix_hr_punch_sync_run_started_at",
        "punch_sync_run",
        [sa.text("started_at DESC")],
        schema="hr",
    )
    op.execute("REVOKE ALL ON hr.punch_sync_run FROM PUBLIC")
    op.execute("GRANT SELECT, INSERT, UPDATE ON hr.punch_sync_run TO mabtech_hr_app")


def downgrade() -> None:
    raise RuntimeError("打卡自动同步历史不可自动删除；回退需另行确认恢复方案")
