"""Allow 'postgraduate' (研究生) in hr.employee.employment_type check constraint.

Non-destructive additive constraint update; existing rows are preserved.
"""

from alembic import op

revision = "hr_0005_postgraduate"
down_revision = "hr_0004_people_analytics"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""DO $$ BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
    END $$""")
    op.drop_constraint("ck_employee_employment_type", "employee", schema="hr", type_="check")
    op.create_check_constraint(
        "ck_employee_employment_type",
        "employee",
        "employment_type IS NULL OR employment_type IN ('regular','intern','postgraduate','dispatch','rehire','other')",
        schema="hr",
    )


def downgrade():
    op.execute("""DO $$ BEGIN
      IF current_database() <> 'mabtech_hr' THEN RAISE EXCEPTION 'Wrong HR database'; END IF;
    END $$""")
    op.drop_constraint("ck_employee_employment_type", "employee", schema="hr", type_="check")
    op.create_check_constraint(
        "ck_employee_employment_type",
        "employee",
        "employment_type IS NULL OR employment_type IN ('regular','intern','dispatch','rehire','other')",
        schema="hr",
    )
