"""Versioned department schedules and per-user table preferences."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "hr_0002_schedule"
down_revision = "hr_0001_personnel"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""DO $$ BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
    END $$""")
    op.create_table("schedule_week",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("department_id", sa.BigInteger(), sa.ForeignKey("hr.department.id"), nullable=False),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.UniqueConstraint("department_id", "week_start"),
        sa.CheckConstraint("extract(isodow from week_start) = 1 AND version >= 0"), schema="hr")
    op.create_table("schedule_revision",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("week_id", sa.BigInteger(), sa.ForeignKey("hr.schedule_week.id"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("snapshot", JSONB(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("actor_name", sa.Text(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("week_id", "version"),
        sa.CheckConstraint("version > 0 AND jsonb_typeof(snapshot) = 'object'"), schema="hr")
    op.create_table("table_preference",
        sa.Column("user_id", sa.Text(), primary_key=True),
        sa.Column("settings", JSONB(), nullable=False), schema="hr")
    op.execute("CREATE TRIGGER protect_history BEFORE UPDATE OR DELETE ON hr.schedule_revision FOR EACH ROW EXECUTE FUNCTION hr.reject_history_mutation()")
    op.execute("REVOKE ALL ON hr.schedule_week, hr.schedule_revision, hr.table_preference FROM PUBLIC")
    op.execute("GRANT SELECT, INSERT ON hr.schedule_week, hr.schedule_revision, hr.table_preference TO mabtech_hr_app")
    op.execute("GRANT UPDATE ON hr.schedule_week, hr.table_preference TO mabtech_hr_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE hr.schedule_week_id_seq, hr.schedule_revision_id_seq TO mabtech_hr_app")


def downgrade():
    raise RuntimeError("排班历史不可自动删除；回退需另行确认恢复方案")
