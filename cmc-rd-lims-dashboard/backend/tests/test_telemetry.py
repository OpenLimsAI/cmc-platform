# 匿名遥测隐私边界、路由模板脱敏、UI 白名单枚举与 30 天留存清理单测
import json
import os
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.core import security, telemetry
from app.core.auth import CurrentUser, require_view
from app.main import app


def test_sanitize_query_meta_drops_pii_and_buckets_ranges():
    raw = {
        "tester": "张三",
        "employee_id": "E00999",
        "groups": "TT7",
        "project_search": "CMAB807",
        "sample_id": "209277",
        "scope": "completed",
        "status_filter": "inprogress",
        "months": "6",
        "start_date": "2026-11-01",
        "end_date": "2026-11-30",
        "as_of": "2026-10-31",
    }
    meta = telemetry.sanitize_query_meta(raw)
    assert meta == {
        "scope": "completed",
        "status_filter": "inprogress",
        "months_bucket": "4-6m",
        "span_bucket": "8-35d",
        "as_of_kind": "historical",
        "has_group_filter": True,
    }
    serialized = json.dumps(meta, ensure_ascii=False)
    for forbidden in ("张三", "E00999", "TT7", "CMAB807", "209277"):
        assert forbidden not in serialized


def test_prune_old_telemetry_files_respects_retention_days(tmp_path: Path):
    old_file = tmp_path / "telemetry_20250101.jsonl"
    new_file = tmp_path / "telemetry_20261222.jsonl"
    old_file.write_text('{"kind":"api_access"}\n', encoding="utf-8")
    new_file.write_text('{"kind":"api_access"}\n', encoding="utf-8")

    # 将旧文件 mtime 设为 40 天前
    old_ts = time.time() - 40 * 86400
    os.utime(old_file, (old_ts, old_ts))

    removed = telemetry.prune_old_telemetry_files(tmp_path, retention_days=30)
    assert removed == 1
    assert not old_file.exists()
    assert new_file.exists()


def test_middleware_logs_route_template_never_employee_id(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(telemetry, "TELEMETRY_DIR", tmp_path)
    monkeypatch.setattr(telemetry, "_last_prune_date", None)
    # 固定启用鉴权，避免无 .env 的 CI 开放模式绕过 401 直接触发 DB 500
    monkeypatch.setattr(security, "auth_configured", lambda: True)
    # 故意请求含工号路径的管理员接口（未携带鉴权 → 401），验证落盘只含路由模板，绝不泄露工号
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.put("/api/v1/admin/employees/SECRET_EMP_99887", json={"is_active": True})
    assert resp.status_code == 401

    files = list(tmp_path.glob("telemetry_*.jsonl"))
    assert len(files) == 1
    text = files[0].read_text(encoding="utf-8")
    assert "SECRET_EMP_99887" not in text
    rows = [json.loads(line) for line in text.strip().splitlines()]
    assert rows[-1]["route"] == "/api/v1/admin/employees/{employee_id}"
    assert rows[-1]["error_class"] == "auth_expired"


def test_ui_telemetry_endpoint_enforces_strict_whitelist(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(telemetry, "TELEMETRY_DIR", tmp_path)
    monkeypatch.setattr(telemetry, "_last_prune_date", None)
    app.dependency_overrides[require_view] = lambda: CurrentUser(
        username="E0001", full_name="测试", roles=("CMC_LIMS_ANALYST",)
    )
    try:
        client = TestClient(app)
        # 合法枚举事件通过
        ok = client.post(
            "/api/v1/lims/telemetry/event",
            json={"page": "tester", "action": "export_csv", "outcome": "ok", "load_ms": 123.4},
        )
        assert ok.status_code == 200
        assert ok.json() == {"ok": True}

        # 尝试夹带未授权额外字段 → 422 拒绝
        bad_extra = client.post(
            "/api/v1/lims/telemetry/event",
            json={"page": "tester", "action": "page_view", "tester": "张三"},
        )
        assert bad_extra.status_code == 422

        # 非白名单 action → 422 拒绝
        bad_enum = client.post(
            "/api/v1/lims/telemetry/event",
            json={"page": "tester", "action": "clicked_secret_button"},
        )
        assert bad_enum.status_code == 422

        files = list(tmp_path.glob("telemetry_*.jsonl"))
        assert len(files) == 1
        text = files[0].read_text(encoding="utf-8")
        assert "张三" not in text
        assert "E0001" not in text
        rows = [json.loads(line) for line in text.strip().splitlines()]
        ui_rows = [r for r in rows if r.get("kind") == "ui_event"]
        assert len(ui_rows) == 1
        assert ui_rows[0]["page"] == "tester"
        assert ui_rows[0]["action"] == "export_csv"
        assert ui_rows[0]["load_ms"] == 123.4
    finally:
        app.dependency_overrides.pop(require_view, None)
