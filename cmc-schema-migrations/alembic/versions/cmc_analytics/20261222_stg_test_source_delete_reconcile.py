"""staging.stg_test 源端删除对账软隔离标记与 mart 视图更新

背景（2026-12-21 实测确认）：
- Oracle SampleManager LIMS 中操作员通过 Test Editing 删项时对 LABLIMS.TEST 执行物理 DELETE；
- rd-lims-etl 仅执行 UPSERT，导致 cmc_analytics 残留源端已删的“幽灵检项”（实测 97 条，其中 61 条 V 态污染在手/超期统计）。

改造（严格遵循白皮书 V0.4 raw append-only 与零物理删除原则）：
1. cmc_rd raw 层保持原样不动；
2. cmc_analytics.staging.stg_test 新增 source_deleted_at / source_delete_run_id / source_delete_reason 三列及活跃部分索引；
3. mart.v_test_task_monitor 保持全部 26 列名与列序不变，追加过滤 t.source_deleted_at IS NULL，全看板自动生效；
4. 新增 mart.v_test_source_deleted 审计视图供追溯与对账。
"""
from alembic import op

revision = "20261222_stg_test_src_del"
down_revision = "20261010_ops_monitor_v1"
branch_labels = None
depends_on = None


_V_TEST_TASK_MONITOR_BASE = """
SELECT
    t.source_id                AS test_id,
    t.source_sample_id         AS sample_id,
    s.project_id,
    s.sample_name,
    s.batch_number,
    s.sample_type,
    s.test_type,
    t.method_code,
    t.method_name,
    s.request_dt,
    s.received_dt              AS sample_received_dt,
    t.groupleader_received_dt,
    t.assigned_dt,
    t.started_dt               AS test_started_dt,
    t.completed_dt             AS test_completed_dt,
    t.authorised_dt            AS test_authorised_dt,
    t.tester,
    t.authoriser,
    t.group_id,
    s.status                   AS sample_status,
    t.status                   AS test_status,
    CASE
        WHEN t.status = 'A'::text                  THEN 'released'::text
        WHEN t.status = 'C'::text                  THEN 'completed'::text
        WHEN t.status = 'V'::text                  THEN 'in_progress'::text
        WHEN t.status = ANY (ARRAY['U','P'])       THEN 'not_started'::text
        WHEN t.status = 'X'::text                  THEN 'cancelled'::text
        ELSE 'unknown'::text
    END AS task_bucket,
    t.assigner,
    t.completer,
    (t.completer = 'IM_USER'::text) AS is_auto_completed,
    mart.fn_biz_days(s.received_dt::date, t.authorised_dt::date) AS biz_days_cycle
FROM staging.stg_test t
LEFT JOIN staging.stg_sample s
       ON s.source_system = t.source_system
      AND s.source_id     = t.source_sample_id
"""


def upgrade() -> None:
    op.execute("""
        ALTER TABLE staging.stg_test
            ADD COLUMN IF NOT EXISTS source_deleted_at     TIMESTAMPTZ,
            ADD COLUMN IF NOT EXISTS source_delete_run_id  BIGINT,
            ADD COLUMN IF NOT EXISTS source_delete_reason  TEXT;
    """)

    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_stg_test_active_source
            ON staging.stg_test (source_system, source_id)
            WHERE source_deleted_at IS NULL;
    """)

    op.execute(f"""
        CREATE OR REPLACE VIEW mart.v_test_task_monitor AS
        {_V_TEST_TASK_MONITOR_BASE}
        WHERE t.source_system = 'rd_samplemanager'::text
          AND t.source_deleted_at IS NULL;
    """)

    op.execute("""
        CREATE OR REPLACE VIEW mart.v_test_source_deleted AS
        SELECT
            t.source_id                AS test_id,
            t.source_sample_id         AS sample_id,
            s.project_id,
            s.sample_name,
            s.batch_number,
            t.method_code,
            t.method_name,
            s.received_dt              AS sample_received_dt,
            t.assigned_dt,
            t.tester,
            t.group_id,
            s.status                   AS sample_status,
            t.status                   AS test_status,
            t.source_deleted_at,
            t.source_delete_run_id,
            t.source_delete_reason
        FROM staging.stg_test t
        LEFT JOIN staging.stg_sample s
               ON s.source_system = t.source_system
              AND s.source_id     = t.source_sample_id
        WHERE t.source_system = 'rd_samplemanager'::text
          AND t.source_deleted_at IS NOT NULL;
    """)

    op.execute("""
        DO $$
        DECLARE
            r text;
        BEGIN
            FOREACH r IN ARRAY ARRAY['lims_reader', 'lims_admin', 'quality_user', 'lucullus_etl']
            LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                    EXECUTE format('GRANT SELECT ON mart.v_test_source_deleted TO %I', r);
                END IF;
            END LOOP;
        END $$;
    """)


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS mart.v_test_source_deleted;")

    op.execute(f"""
        CREATE OR REPLACE VIEW mart.v_test_task_monitor AS
        {_V_TEST_TASK_MONITOR_BASE}
        WHERE t.source_system = 'rd_samplemanager'::text;
    """)

    op.execute("DROP INDEX IF EXISTS staging.idx_stg_test_active_source;")

    op.execute("""
        ALTER TABLE staging.stg_test
            DROP COLUMN IF EXISTS source_delete_reason,
            DROP COLUMN IF EXISTS source_delete_run_id,
            DROP COLUMN IF EXISTS source_deleted_at;
    """)
