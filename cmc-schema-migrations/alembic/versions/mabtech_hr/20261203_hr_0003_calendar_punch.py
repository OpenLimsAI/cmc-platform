"""Company work calendar, source person mappings, and punch imports."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "hr_0003_calendar_punch"
down_revision = "hr_0002_schedule"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""DO $$ BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
    END $$""")
    op.create_table(
        "work_calendar",
        sa.Column("calendar_date", sa.Date(), primary_key=True),
        sa.Column("day_type", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("updated_by", sa.Text(), nullable=False),
        sa.Column("updated_by_name", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("day_type IN ('holiday', 'makeup_workday')"),
        sa.CheckConstraint("length(btrim(label)) > 0"),
        schema="hr",
    )
    op.create_table(
        "source_person_mapping",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("source_type", sa.Text(), nullable=False, server_default=sa.text("'punch'")),
        sa.Column("source_account", sa.Text(), nullable=False),
        sa.Column("source_employee_number", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("source_name", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("hr.employee.id"), nullable=True),
        sa.Column("mapping_status", sa.Text(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("actor_name", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("length(btrim(source_account)) > 0"),
        sa.CheckConstraint("mapping_status IN ('mapped', 'ignored')"),
        sa.CheckConstraint(
            "(mapping_status = 'mapped' AND employee_id IS NOT NULL) OR (mapping_status = 'ignored' AND employee_id IS NULL)"
        ),
        schema="hr",
    )
    op.create_index(
        "uq_hr_source_person_account",
        "source_person_mapping",
        ["source_type", "source_account"],
        unique=True,
        schema="hr",
        postgresql_where=sa.text("length(btrim(source_account)) > 0"),
    )
    op.create_table(
        "punch_import",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False, unique=True),
        sa.Column("report_format", sa.Text(), nullable=False),
        sa.Column("original_name", sa.Text(), nullable=False),
        sa.Column("archive_name", sa.Text(), nullable=False),
        sa.Column("sheet_name", sa.Text(), nullable=False),
        sa.Column("parser_version", sa.Text(), nullable=False),
        sa.Column("preview_version", sa.Integer(), nullable=False),
        sa.Column("coverage_start", sa.Date(), nullable=False),
        sa.Column("coverage_end", sa.Date(), nullable=False),
        sa.Column("preview_summary", pg.JSONB(), nullable=False),
        sa.Column("rows", pg.JSONB(), nullable=False),
        sa.Column("errors", pg.JSONB(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("actor_name", sa.Text(), nullable=False),
        sa.Column("result", pg.JSONB(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("report_format IN ('monthly', 'daily')"),
        sa.CheckConstraint("coverage_end >= coverage_start"),
        schema="hr",
    )
    op.create_table(
        "punch_day_record",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("import_id", pg.UUID(as_uuid=True), sa.ForeignKey("hr.punch_import.id"), nullable=False),
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("hr.employee.id"), nullable=True),
        sa.Column("source_account", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("source_employee_number", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("source_name", sa.Text(), nullable=False),
        sa.Column("source_department", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("punch_date", sa.Date(), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("punch_times", pg.JSONB(), nullable=False),
        sa.Column("has_missing_placeholder", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("notes", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("superseded_by_id", sa.BigInteger(), sa.ForeignKey("hr.punch_day_record.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("jsonb_typeof(punch_times) = 'array'"),
        schema="hr",
    )
    op.create_index(
        "ix_hr_punch_day_employee_date",
        "punch_day_record",
        ["employee_id", "punch_date"],
        schema="hr",
        postgresql_where=sa.text("is_active = true AND employee_id IS NOT NULL"),
    )
    op.create_index(
        "uq_hr_punch_day_active_account_date",
        "punch_day_record",
        ["source_account", "punch_date"],
        unique=True,
        schema="hr",
        postgresql_where=sa.text("is_active = true AND length(btrim(source_account)) > 0"),
    )
    op.create_index("ix_hr_punch_day_date", "punch_day_record", ["punch_date"], schema="hr")
    op.create_index("ix_hr_punch_day_import", "punch_day_record", ["import_id"], schema="hr")
    op.execute(
        "CREATE TRIGGER protect_punch_delete BEFORE DELETE ON hr.punch_day_record FOR EACH ROW EXECUTE FUNCTION hr.reject_history_mutation()"
    )
    op.execute(
        "REVOKE ALL ON hr.work_calendar, hr.source_person_mapping, hr.punch_import, hr.punch_day_record FROM PUBLIC"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON hr.work_calendar TO mabtech_hr_app")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON hr.source_person_mapping, hr.punch_import, hr.punch_day_record TO mabtech_hr_app"
    )
    op.execute(
        "GRANT USAGE, SELECT ON SEQUENCE hr.source_person_mapping_id_seq, hr.punch_day_record_id_seq TO mabtech_hr_app"
    )


def downgrade():
    raise RuntimeError("考勤与日历历史不可自动删除；回退需另行确认恢复方案")
