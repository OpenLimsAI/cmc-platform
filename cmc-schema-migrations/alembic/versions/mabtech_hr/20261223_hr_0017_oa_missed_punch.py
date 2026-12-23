"""Extend OA read-only mirror tables to support company-wide missed-punch proofs (formtable_main_60).

- Extends hr.oa_record source_table check constraint to include 'formtable_main_60'
  and record_kind check constraint to include 'missed_punch'.
- Adds hr.oa_sync_run.sync_scope ('auto_schedule' | 'missed_punch' | 'full'),
  defaulting historical rows to 'auto_schedule' so missed-punch sync freshness
  can be tracked accurately alongside department auto-scheduling runs.
"""

import sqlalchemy as sa
from alembic import op

revision = "hr_0017_oa_missed_punch"
down_revision = "hr_0016_punch_auto_sync"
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
              AND rel.relname = 'oa_record'
              AND con.contype = 'c'
              AND (
                pg_get_constraintdef(con.oid) LIKE '%source_table%'
                OR pg_get_constraintdef(con.oid) LIKE '%record_kind%'
              )
          LOOP
            EXECUTE format('ALTER TABLE hr.oa_record DROP CONSTRAINT %I', cname);
          END LOOP;
        END $$"""
    )

    op.create_check_constraint(
        "ck_oa_record_source_table",
        "oa_record",
        "source_table IN ("
        "'formtable_main_59', 'formtable_main_58', 'formtable_main_60', "
        "'formtable_main_61', 'formtable_main_69'"
        ")",
        schema="hr",
    )
    op.create_check_constraint(
        "ck_oa_record_kind",
        "oa_record",
        "record_kind IN ("
        "'leave', 'cancel_leave', 'overtime', 'local_outing', 'business_trip', 'missed_punch'"
        ")",
        schema="hr",
    )

    op.add_column(
        "oa_sync_run",
        sa.Column(
            "sync_scope",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'auto_schedule'"),
        ),
        schema="hr",
    )
    op.create_check_constraint(
        "ck_oa_sync_run_scope",
        "oa_sync_run",
        "sync_scope IN ('auto_schedule', 'missed_punch', 'full')",
        schema="hr",
    )


def downgrade() -> None:
    raise RuntimeError("OA 补卡同步历史与单据镜像不可自动删除；回退需另行确认恢复方案")
