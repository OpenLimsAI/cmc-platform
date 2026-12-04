"""People analytics foundation: employment fields, separation classification, effective-dated
assignments, department tree, headcount plans, month-end snapshots and monthly commentary.

Additive only: existing rows are preserved; every current employee receives one baseline
assignment row whose start date is unknown (NULL), never inferred from the hire date.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "hr_0004_people_analytics"
down_revision = "hr_0003_calendar_punch"
branch_labels = None
depends_on = None

APPEND_ONLY = (
    "separation_record",
    "employee_assignment",
    "headcount_plan",
    "headcount_adjustment",
    "headcount_snapshot",
    "headcount_plan_snapshot",
    "monthly_commentary",
)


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

    # --- employee: structured employment fields (all optional) ---------------------------------
    op.add_column("employee", sa.Column("employment_type", sa.Text()), schema="hr")
    op.add_column("employee", sa.Column("hire_date", sa.Date()), schema="hr")
    op.add_column("employee", sa.Column("job_sequence", sa.Text()), schema="hr")
    op.add_column("employee", sa.Column("is_key_position", sa.Boolean()), schema="hr")
    op.add_column(
        "employee",
        sa.Column("supervisor_employee_id", sa.BigInteger(), sa.ForeignKey("hr.employee.id")),
        schema="hr",
    )
    op.add_column("employee", sa.Column("contract_type", sa.Text()), schema="hr")
    op.add_column("employee", sa.Column("contract_start_date", sa.Date()), schema="hr")
    op.add_column("employee", sa.Column("contract_end_date", sa.Date()), schema="hr")
    op.add_column("employee", sa.Column("fixed_term_contract_count", sa.Integer()), schema="hr")
    op.create_check_constraint(
        "ck_employee_employment_type",
        "employee",
        "employment_type IS NULL OR employment_type IN ('regular','intern','dispatch','rehire','other')",
        schema="hr",
    )
    op.create_check_constraint(
        "ck_employee_job_sequence",
        "employee",
        "job_sequence IS NULL OR job_sequence IN ('management','rd_tech','production','quality','support')",
        schema="hr",
    )
    op.create_check_constraint(
        "ck_employee_contract_type",
        "employee",
        "contract_type IS NULL OR contract_type IN ('fixed_term','open_ended','task_based','other')",
        schema="hr",
    )
    op.create_check_constraint(
        "ck_employee_contract_dates",
        "employee",
        "contract_start_date IS NULL OR contract_end_date IS NULL OR contract_end_date >= contract_start_date",
        schema="hr",
    )
    op.create_check_constraint(
        "ck_employee_contract_count",
        "employee",
        "fixed_term_contract_count IS NULL OR fixed_term_contract_count >= 0",
        schema="hr",
    )
    op.create_check_constraint(
        "ck_employee_supervisor_not_self",
        "employee",
        "supervisor_employee_id IS NULL OR supervisor_employee_id <> id",
        schema="hr",
    )
    op.create_index("ix_hr_employee_supervisor", "employee", ["supervisor_employee_id"], schema="hr")

    # --- department: two-level tree, leader and optimistic version -----------------------------
    op.add_column(
        "department",
        sa.Column("parent_id", sa.BigInteger(), sa.ForeignKey("hr.department.id")),
        schema="hr",
    )
    op.add_column(
        "department",
        sa.Column("unit_type", sa.Text(), nullable=False, server_default=sa.text("'department'")),
        schema="hr",
    )
    op.add_column(
        "department",
        sa.Column("leader_employee_id", sa.BigInteger(), sa.ForeignKey("hr.employee.id")),
        schema="hr",
    )
    op.add_column(
        "department", sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")), schema="hr"
    )
    op.add_column(
        "department", sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")), schema="hr"
    )
    op.create_check_constraint(
        "ck_department_unit_type", "department", "unit_type IN ('segment','department')", schema="hr"
    )
    op.create_check_constraint(
        "ck_department_segment_root",
        "department",
        "(unit_type = 'segment' AND parent_id IS NULL) OR unit_type = 'department'",
        schema="hr",
    )
    op.create_check_constraint(
        "ck_department_parent_not_self", "department", "parent_id IS NULL OR parent_id <> id", schema="hr"
    )
    op.create_check_constraint("ck_department_version", "department", "version >= 1", schema="hr")
    op.create_index("ix_hr_department_parent", "department", ["parent_id"], schema="hr")
    op.create_index("ix_hr_department_leader", "department", ["leader_employee_id"], schema="hr")

    # --- separation classification (per separation event) --------------------------------------
    op.create_table(
        "separation_record",
        sa.Column("event_id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("hr.employee.id"), nullable=False),
        sa.Column("last_work_date", sa.Date(), nullable=False),
        sa.Column("separation_subtype", sa.Text(), nullable=False),
        sa.Column("separation_category", sa.Text(), nullable=False),
        sa.Column("primary_reason", sa.Text()),
        sa.Column("secondary_reason", sa.Text()),
        sa.Column("is_regrettable", sa.Boolean()),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("basis_note", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("corrects_event_id", pg.UUID(as_uuid=True)),
        *actor_columns(),
        sa.CheckConstraint(
            "separation_subtype IN ('voluntary_resign','voluntary_non_renewal','probation_fail',"
            "'misconduct_dismissal','mutual_termination','company_non_renewal','redundancy',"
            "'retirement','other')"
        ),
        sa.CheckConstraint(
            "separation_category = CASE"
            " WHEN separation_subtype IN ('voluntary_resign','voluntary_non_renewal') THEN 'voluntary'"
            " WHEN separation_subtype IN ('retirement','other') THEN 'other'"
            " ELSE 'involuntary' END"
        ),
        sa.CheckConstraint(
            "primary_reason IS NULL OR primary_reason IN "
            "('compensation','career','workload','management','personal','study','health','other')"
        ),
        sa.CheckConstraint(
            "secondary_reason IS NULL OR (secondary_reason IN "
            "('compensation','career','workload','management','personal','study','health','other')"
            " AND primary_reason IS NOT NULL AND secondary_reason <> primary_reason)"
        ),
        sa.CheckConstraint(
            "(separation_category = 'voluntary' AND primary_reason IS NOT NULL AND is_regrettable IS NOT NULL)"
            " OR (separation_category <> 'voluntary' AND primary_reason IS NULL AND secondary_reason IS NULL"
            " AND is_regrettable IS NULL)"
        ),
        sa.CheckConstraint("source IN ('online','backfill')"),
        sa.CheckConstraint("source <> 'backfill' OR length(btrim(basis_note)) > 0"),
        schema="hr",
    )
    op.create_index("ix_hr_separation_record_employee", "separation_record", ["employee_id"], schema="hr")
    op.create_index("ix_hr_separation_record_date", "separation_record", ["last_work_date"], schema="hr")

    # --- effective-dated assignment history -----------------------------------------------------
    op.create_table(
        "employee_assignment",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("hr.employee.id"), nullable=False),
        sa.Column("valid_from", sa.Date()),
        sa.Column("department_id", sa.BigInteger(), sa.ForeignKey("hr.department.id"), nullable=False),
        sa.Column("job_grade", sa.Text(), nullable=False),
        sa.Column("position_name", sa.Text()),
        sa.Column("job_title", sa.Text()),
        sa.Column("employment_type", sa.Text()),
        sa.Column("legal_entity", sa.Text()),
        sa.Column("change_type", sa.Text(), nullable=False),
        sa.Column("is_baseline", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("employee_version", sa.Integer(), nullable=False),
        sa.Column("supersedes_id", sa.BigInteger(), sa.ForeignKey("hr.employee_assignment.id")),
        sa.Column("note", sa.Text(), nullable=False, server_default=sa.text("''")),
        *actor_columns(),
        sa.CheckConstraint(
            "change_type IN ('baseline','hire','transfer','promotion','demotion','lateral',"
            "'employment_type_change','legal_entity_change','correction')"
        ),
        sa.CheckConstraint("valid_from IS NOT NULL OR change_type IN ('baseline','hire','correction')"),
        sa.CheckConstraint("is_baseline = (change_type = 'baseline')"),
        sa.CheckConstraint("(change_type = 'correction') = (supersedes_id IS NOT NULL)"),
        schema="hr",
    )
    op.create_index("ix_hr_assignment_employee", "employee_assignment", ["employee_id"], schema="hr")
    op.create_index("ix_hr_assignment_valid_from", "employee_assignment", ["valid_from"], schema="hr")
    op.create_index(
        "uq_hr_assignment_supersedes",
        "employee_assignment",
        ["supersedes_id"],
        unique=True,
        schema="hr",
        postgresql_where=sa.text("supersedes_id IS NOT NULL"),
    )

    # --- headcount plans and adjustments --------------------------------------------------------
    op.create_table(
        "headcount_plan",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("plan_year", sa.Integer(), nullable=False),
        sa.Column("department_id", sa.BigInteger(), sa.ForeignKey("hr.department.id"), nullable=False),
        sa.Column("planned_count", sa.Integer(), nullable=False),
        sa.Column("basis", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("supersedes_id", sa.BigInteger(), sa.ForeignKey("hr.headcount_plan.id")),
        *actor_columns(),
        sa.CheckConstraint("plan_year BETWEEN 2000 AND 2100"),
        sa.CheckConstraint("planned_count >= 0"),
        schema="hr",
    )
    op.create_index("ix_hr_headcount_plan_year", "headcount_plan", ["plan_year", "department_id"], schema="hr")
    op.create_index(
        "uq_hr_headcount_plan_supersedes",
        "headcount_plan",
        ["supersedes_id"],
        unique=True,
        schema="hr",
        postgresql_where=sa.text("supersedes_id IS NOT NULL"),
    )
    op.create_table(
        "headcount_adjustment",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("department_id", sa.BigInteger(), sa.ForeignKey("hr.department.id"), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("delta", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("basis_ref", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("reverses_id", sa.BigInteger(), sa.ForeignKey("hr.headcount_adjustment.id")),
        *actor_columns(),
        sa.CheckConstraint("delta <> 0"),
        sa.CheckConstraint("length(btrim(reason)) > 0"),
        schema="hr",
    )
    op.create_index(
        "ix_hr_headcount_adjustment_date", "headcount_adjustment", ["department_id", "effective_date"], schema="hr"
    )
    op.create_index(
        "uq_hr_headcount_adjustment_reverses",
        "headcount_adjustment",
        ["reverses_id"],
        unique=True,
        schema="hr",
        postgresql_where=sa.text("reverses_id IS NOT NULL"),
    )

    # --- month-end snapshots --------------------------------------------------------------------
    op.create_table(
        "headcount_snapshot_run",
        sa.Column("snapshot_month", sa.Date(), primary_key=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("row_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("rules_version", sa.Text(), nullable=False),
        sa.Column("error", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.CheckConstraint("extract(day from snapshot_month) = 1"),
        sa.CheckConstraint("status IN ('success','failed')"),
        schema="hr",
    )
    op.create_table(
        "headcount_snapshot",
        sa.Column("snapshot_month", sa.Date(), primary_key=True),
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("hr.employee.id"), primary_key=True),
        sa.Column("department_id", sa.BigInteger(), sa.ForeignKey("hr.department.id"), nullable=False),
        sa.Column("segment_id", sa.BigInteger(), sa.ForeignKey("hr.department.id")),
        sa.Column("employment_type", sa.Text()),
        sa.Column("legal_entity", sa.Text()),
        sa.Column("job_grade", sa.Text(), nullable=False),
        sa.Column("job_sequence", sa.Text()),
        sa.Column("on_probation", sa.Boolean()),
        sa.CheckConstraint("extract(day from snapshot_month) = 1"),
        schema="hr",
    )
    op.create_table(
        "headcount_plan_snapshot",
        sa.Column("snapshot_month", sa.Date(), primary_key=True),
        sa.Column("department_id", sa.BigInteger(), sa.ForeignKey("hr.department.id"), primary_key=True),
        sa.Column("annual_plan", sa.Integer()),
        sa.Column("current_plan", sa.Integer()),
        sa.CheckConstraint("extract(day from snapshot_month) = 1"),
        schema="hr",
    )

    # --- monthly HR commentary (versioned) ------------------------------------------------------
    op.create_table(
        "monthly_commentary",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("scope_type", sa.Text(), nullable=False),
        sa.Column("scope_id", sa.BigInteger(), sa.ForeignKey("hr.department.id")),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        *actor_columns(),
        sa.CheckConstraint("extract(day from month) = 1"),
        sa.CheckConstraint("scope_type IN ('company','segment')"),
        sa.CheckConstraint("(scope_type = 'company') = (scope_id IS NULL)"),
        sa.CheckConstraint("version >= 1"),
        schema="hr",
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_hr_monthly_commentary_version ON hr.monthly_commentary"
        " (month, scope_type, coalesce(scope_id, 0), version)"
    )

    # --- baseline: one row per existing employee, start unknown --------------------------------
    op.execute("""
        INSERT INTO hr.employee_assignment(
            employee_id, valid_from, department_id, job_grade, position_name, job_title,
            employment_type, legal_entity, change_type, is_baseline, source, employee_version,
            actor_id, actor_name)
        SELECT id, NULL, department_id, job_grade, profile->>'position_name', profile->>'job_title',
               NULL, profile->>'employment_relationship', 'baseline', true, 'baseline', version,
               'migration:hr_0004_people_analytics', '迁移基线（起始日期未知）'
        FROM hr.employee ORDER BY id
    """)

    for table in APPEND_ONLY:
        op.execute(
            f"CREATE TRIGGER protect_history BEFORE UPDATE OR DELETE ON hr.{table}"
            " FOR EACH ROW EXECUTE FUNCTION hr.reject_history_mutation()"
        )
    tables = ", ".join(f"hr.{t}" for t in (*APPEND_ONLY, "headcount_snapshot_run"))
    op.execute(f"REVOKE ALL ON {tables} FROM PUBLIC")
    op.execute(f"GRANT SELECT, INSERT ON {tables} TO mabtech_hr_app")
    op.execute("GRANT UPDATE ON hr.headcount_snapshot_run, hr.department TO mabtech_hr_app")
    op.execute(
        "GRANT USAGE, SELECT ON SEQUENCE hr.employee_assignment_id_seq, hr.headcount_plan_id_seq,"
        " hr.headcount_adjustment_id_seq, hr.monthly_commentary_id_seq TO mabtech_hr_app"
    )


def downgrade():
    raise RuntimeError("人事分析历史（任职、离职分类、编制与快照）不可自动删除；回退需另行确认恢复方案")
