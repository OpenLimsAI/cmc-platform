"""HR personnel, revisions, audit, scoped access and import preview.

Revision ID: hr_0001_personnel
Revises: None
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "hr_0001_personnel"
down_revision = None
branch_labels = None
depends_on = None


def pk():
    return sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True)


def created(name="created_at"):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def upgrade():
    # Role is provisioned before the migration; this migration never creates login credentials.
    op.execute("""DO $$ BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
      IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mabtech_hr_app')
        THEN RAISE EXCEPTION 'Provision mabtech_hr_app before migrating'; END IF;
    END $$""")
    op.execute("CREATE SCHEMA hr")
    op.execute("REVOKE ALL ON SCHEMA hr FROM PUBLIC")
    op.create_table(
        "department",
        pk(),
        sa.Column("name", sa.Text(), nullable=False, unique=True),
        sa.CheckConstraint("length(btrim(name)) > 0"),
        schema="hr",
    )
    op.create_table(
        "employee",
        pk(),
        sa.Column("employee_number", sa.Text(), nullable=False),
        sa.Column("employee_name", sa.Text(), nullable=False),
        sa.Column("department_id", sa.BigInteger(), sa.ForeignKey("hr.department.id"), nullable=False),
        sa.Column("job_grade", sa.Text(), nullable=False),
        sa.Column("profile", pg.JSONB(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("last_work_date", sa.Date()),
        sa.Column("separation_event_id", pg.UUID(as_uuid=True)),
        created(),
        created("updated_at"),
        sa.CheckConstraint("version >= 1"),
        sa.CheckConstraint(
            "length(btrim(employee_number)) > 0 AND length(btrim(employee_name)) > 0 AND length(btrim(job_grade)) > 0"
        ),
        sa.CheckConstraint("jsonb_typeof(profile) = 'object'"),
        sa.CheckConstraint("(last_work_date IS NULL) = (separation_event_id IS NULL)"),
        schema="hr",
    )
    op.create_index("ix_hr_employee_number", "employee", ["employee_number"], schema="hr")
    op.create_index("ix_hr_employee_department", "employee", ["department_id"], schema="hr")
    op.create_table(
        "employee_revision",
        pk(),
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("hr.employee.id"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("snapshot", pg.JSONB(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("business_date", sa.Date()),
        created("recorded_at"),
        sa.UniqueConstraint("employee_id", "version"),
        schema="hr",
    )
    op.create_table(
        "audit_event",
        pk(),
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("hr.employee.id")),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("actor_name", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text()),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("before", pg.JSONB()),
        sa.Column("after", pg.JSONB()),
        sa.Column("details", pg.JSONB(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        created("recorded_at"),
        schema="hr",
    )
    for field in ("employee_id", "action", "actor_id", "recorded_at"):
        op.create_index(f"ix_hr_audit_{field}", "audit_event", [field], schema="hr")
    op.create_table(
        "request_record",
        sa.Column("actor_id", sa.Text(), primary_key=True),
        sa.Column("request_id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("response", pg.JSONB(), nullable=False),
        created(),
        schema="hr",
    )
    op.create_table(
        "manager_department_scope",
        sa.Column("user_id", sa.Text(), primary_key=True),
        sa.Column("department_id", sa.BigInteger(), sa.ForeignKey("hr.department.id"), primary_key=True),
        sa.Column("valid_from", sa.Date()),
        sa.Column("valid_until", sa.Date()),
        sa.CheckConstraint("valid_from IS NULL OR valid_until IS NULL OR valid_until >= valid_from"),
        schema="hr",
    )
    op.create_table(
        "personnel_import",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False, unique=True),
        sa.Column("original_name", sa.Text(), nullable=False),
        sa.Column("archive_name", sa.Text(), nullable=False),
        sa.Column("sheet_name", sa.Text(), nullable=False),
        sa.Column("parser_version", sa.Text(), nullable=False),
        sa.Column("preview_version", sa.Integer(), nullable=False),
        sa.Column("rows", pg.JSONB(), nullable=False),
        sa.Column("errors", pg.JSONB(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("result", pg.JSONB()),
        created(),
        schema="hr",
    )
    op.execute("""CREATE FUNCTION hr.reject_history_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN RAISE EXCEPTION 'HR history is append-only'; END $$""")
    for table in ("audit_event", "employee_revision", "request_record"):
        op.execute(
            f"CREATE TRIGGER protect_history BEFORE UPDATE OR DELETE ON hr.{table} FOR EACH ROW EXECUTE FUNCTION hr.reject_history_mutation()"
        )
    op.execute("REVOKE ALL ON ALL TABLES IN SCHEMA hr FROM PUBLIC")
    op.execute("GRANT USAGE ON SCHEMA hr TO mabtech_hr_app")
    op.execute("GRANT SELECT ON ALL TABLES IN SCHEMA hr TO mabtech_hr_app")
    op.execute(
        "GRANT INSERT ON hr.department, hr.employee, hr.employee_revision, hr.audit_event, hr.request_record, hr.personnel_import TO mabtech_hr_app"
    )
    op.execute("GRANT UPDATE ON hr.employee, hr.personnel_import TO mabtech_hr_app")
    op.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA hr TO mabtech_hr_app")
    op.execute("GRANT SELECT ON public.alembic_version TO mabtech_hr_app")


def downgrade():
    raise RuntimeError("HR 初始迁移不自动删除人员和审计历史；回退须制定并确认独立恢复方案")
