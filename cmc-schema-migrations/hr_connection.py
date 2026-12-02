"""Explicit HR-only target configuration. Never reuse RD/MDM application credentials."""

from sqlalchemy import URL


def hr_database_url(environ):
    required = ("HR_PG_HOST", "HR_PG_PORT", "HR_PG_USER", "HR_PG_PASSWORD")
    if any(not environ.get(key) for key in required):
        raise RuntimeError("mabtech_hr 迁移必须单独配置 HR_PG_HOST/PORT/USER/PASSWORD，不回落到共享凭据")
    try:
        port = int(environ["HR_PG_PORT"])
    except ValueError as exc:
        raise RuntimeError("HR_PG_PORT 必须是明确端口整数") from exc
    if not 1 <= port <= 65535:
        raise RuntimeError("HR_PG_PORT 超出范围")
    return URL.create(
        "postgresql+psycopg2",
        host=environ["HR_PG_HOST"],
        port=port,
        username=environ["HR_PG_USER"],
        password=environ["HR_PG_PASSWORD"],
        database="mabtech_hr",
    )
