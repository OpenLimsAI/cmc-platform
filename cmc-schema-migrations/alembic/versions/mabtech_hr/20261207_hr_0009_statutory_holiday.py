"""Allow 'statutory_holiday' (法定节假日 · 3倍) in hr.work_calendar.day_type.

Distinguishes:
- statutory_holiday: 法定节假日（3倍法定加班日）
- holiday: 节假日调休休息日（视同休息日）
- makeup_workday: 调休补班工作日

Non-destructive additive check constraint update; existing rows are preserved.
"""

from alembic import op

revision = "hr_0009_statutory_holiday"
down_revision = "hr_0008_org_multi_leaders"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""DO $$
    DECLARE cname text;
    BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
      FOR cname IN
        SELECT conname
        FROM pg_constraint
        WHERE conrelid = 'hr.work_calendar'::regclass
          AND contype = 'c'
          AND pg_get_constraintdef(oid) LIKE '%day_type%'
      LOOP
        EXECUTE format('ALTER TABLE hr.work_calendar DROP CONSTRAINT %I', cname);
      END LOOP;
    END $$""")
    op.create_check_constraint(
        "ck_work_calendar_day_type",
        "work_calendar",
        "day_type IN ('statutory_holiday', 'holiday', 'makeup_workday')",
        schema="hr",
    )


def downgrade():
    op.execute("""DO $$ BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
    END $$""")
    op.drop_constraint("ck_work_calendar_day_type", "work_calendar", schema="hr", type_="check")
    op.create_check_constraint(
        "work_calendar_day_type_check",
        "work_calendar",
        "day_type IN ('holiday', 'makeup_workday')",
        schema="hr",
    )
