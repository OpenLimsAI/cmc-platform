"""Allow hr.department.unit_type to be NULL for standalone departments without 1st/2nd tier.

Revision ID: hr_0014_nullable_unit_type
Revises: hr_0013_department_archive
Create Date: 2026-12-10
"""

from alembic import op

revision = "hr_0014_nullable_unit_type"
down_revision = "hr_0013_department_archive"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("department", "unit_type", nullable=True, schema="hr")
    op.drop_constraint("ck_department_unit_type", "department", schema="hr", type_="check")
    op.create_check_constraint(
        "ck_department_unit_type",
        "department",
        "unit_type IS NULL OR unit_type IN ('segment','department')",
        schema="hr",
    )
    op.drop_constraint("ck_department_segment_root", "department", schema="hr", type_="check")
    op.create_check_constraint(
        "ck_department_segment_root",
        "department",
        "(unit_type IS NULL AND parent_id IS NULL) OR (unit_type = 'segment' AND parent_id IS NULL) OR unit_type = 'department'",
        schema="hr",
    )


def downgrade() -> None:
    op.execute("UPDATE hr.department SET unit_type = 'department' WHERE unit_type IS NULL")
    op.drop_constraint("ck_department_segment_root", "department", schema="hr", type_="check")
    op.create_check_constraint(
        "ck_department_segment_root",
        "department",
        "(unit_type = 'segment' AND parent_id IS NULL) OR unit_type = 'department'",
        schema="hr",
    )
    op.drop_constraint("ck_department_unit_type", "department", schema="hr", type_="check")
    op.create_check_constraint(
        "ck_department_unit_type",
        "department",
        "unit_type IN ('segment','department')",
        schema="hr",
    )
    op.alter_column("department", "unit_type", nullable=False, schema="hr")
