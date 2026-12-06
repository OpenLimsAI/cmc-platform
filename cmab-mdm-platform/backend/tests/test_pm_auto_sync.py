"""Automatic MDM -> PM project sync contract & database persistence tests."""
import hashlib
import hmac
import json
import os

import httpx
import pytest
from app.core.config import settings
from app.domains.auth.models import User
from app.domains.prs.pm_reference import PMReferenceClient
from app.domains.prs.pm_sync import PMSyncClient, ProjectPMSyncService
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

SECRET = "test-mdm-pm-sync-secret-0123456789abcdef"


@pytest.fixture(autouse=True)
def isolated_only():
    assert os.environ.get("TEST_DB") == "cmab_test"
    assert settings.DATABASE_URL_SYNC.endswith("/cmab_test")


def _verify_bearer(auth: str, expected_message: str) -> None:
    assert auth.startswith("Bearer mdm-sync.")
    token = auth[len("Bearer ") :]
    prefix, ts_str, sig = token.split(".")
    assert prefix == "mdm-sync"
    expected_sig = hmac.new(
        SECRET.encode("utf-8"), f"{ts_str}.{expected_message}".encode("utf-8"), hashlib.sha256
    ).hexdigest()
    assert hmac.compare_digest(sig, expected_sig)


async def test_auto_sync_create_update_delete_and_hmac_reference(admin_client):
    created = await admin_client.post(
        "/api/v1/projects",
        json={
            "project_name": "自动同步单向治理验证",
            "project_type": "cmc",
            "project_category": "non_asset",
            "project_nature": "platform",
            "owning_function": "cmc",
            "description": "主数据初始描述",
        },
    )
    assert created.status_code == 201, created.text
    code = created.json()["data"]["project_code"]

    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/v1/integration/mdm/projects":
            raw = request.content.decode("utf-8")
            _verify_bearer(request.headers["Authorization"], raw)
            body = json.loads(raw)
            captured.append(body)
            pm_id = body.get("existing_pm_project_id") or f"p-mdm-sync-{body['source_project_id']}"
            pm_status = "已归档" if body["deleted"] else "活跃"
            ref = {
                "id": pm_id,
                "code": body["mdm"]["project_code"],
                "name": body["mdm"]["project_name"],
                "status": pm_status,
                "bindable": pm_status in {"活跃", "暂停"},
            }
            return httpx.Response(
                200,
                json={
                    "request_id": body["request_id"],
                    "source_id": body["source_id"],
                    "source_project_id": body["source_project_id"],
                    "project_id": pm_id,
                    "code": ref["code"],
                    "name": ref["name"],
                    "status": pm_status,
                    "bindable": ref["bindable"],
                    "project": ref,
                },
            )
        if request.method == "GET" and request.url.path.endswith("/integration-reference"):
            _verify_bearer(request.headers["Authorization"], f"GET:{request.url.path}")
            pm_id = request.url.path.split("/")[-2]
            return httpx.Response(
                200,
                json={
                    "id": pm_id,
                    "code": code,
                    "name": captured[-1]["mdm"]["project_name"],
                    "status": "活跃",
                    "bindable": True,
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    sync_client = PMSyncClient("https://pm.openlims.ai", SECRET, transport=transport)
    ref_client = PMReferenceClient("https://pm.openlims.ai", "", sync_secret=SECRET, transport=transport)

    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as db:
            admin = (await db.execute(select(User).where(User.username == "admin"))).scalar_one()

        svc = ProjectPMSyncService(client=sync_client, session_factory=factory)
        result = await svc.sync(code, admin)
        assert result["link"]["pm_project_code"] == code
        assert result["link"]["pm_project_name"] == "自动同步单向治理验证"
        pm_id = result["link"]["pm_project_id"]

        # Verify HMAC-signed read-only reference client
        verified_ref = await ref_client.get(pm_id)
        assert verified_ref.code == code and verified_ref.bindable is True

        # Update name in MDM -> sync preserves 1:1 link and updates PM snapshot
        detail = (await admin_client.get(f"/api/v1/projects/{code}")).json()["data"]
        upd = await admin_client.put(
            f"/api/v1/projects/{code}",
            json={
                "version": detail["version"],
                "change_reason": "测试主数据改名同步",
                "project_name": "自动同步已改名项目",
            },
        )
        assert upd.status_code == 200, upd.text
        result2 = await svc.sync(code, admin)
        assert result2["link"]["pm_project_id"] == pm_id
        assert result2["link"]["pm_project_name"] == "自动同步已改名项目"
        assert captured[-1]["existing_pm_project_id"] == pm_id

        # Soft delete in MDM -> sync sends deleted=True
        deleted = await admin_client.request(
            "DELETE",
            f"/api/v1/projects/{code}",
            json={"change_reason": "测试主数据软删除同步清理"},
        )
        assert deleted.status_code == 204
        del_result = await svc.sync(code, admin, include_deleted=True)
        assert del_result["deleted"] is True
        assert captured[-1]["deleted"] is True

        async with engine.connect() as conn:
            count = (
                await conn.execute(
                    text("SELECT count(*) FROM prs.project_pm_link WHERE pm_project_id = :id"),
                    {"id": pm_id},
                )
            ).scalar_one()
            assert count == 1
    finally:
        await engine.dispose()
