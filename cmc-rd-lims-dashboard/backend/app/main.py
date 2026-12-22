# FastAPI 应用入口：注册路由、异常处理器、轻量使用/慢请求日志、启动/关闭事件
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_router
from app.core import database, security
from app.core.config import settings
from app.core.exceptions import LIMSException, lims_exception_handler
from app.core.logging import configure_logging, logger
from app.core.telemetry import classify_error, sanitize_query_meta, write_telemetry_record


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    # AUTH_REQUIRED=true 但没配验签密钥 → 拒绝启动，防止生产漏配把看板裸奔
    if settings.auth_required and not security.auth_configured():
        raise RuntimeError("AUTH_REQUIRED=true 但未配置 JWT_SECRET_KEY / JWT_PUBLIC_KEY_PATH")
    logger.info("CMC R&D LIMS Dashboard 后端启动")
    yield
    # 优雅关闭时归还连接池
    await database.analytics_engine.dispose()
    await database.mdm_engine.dispose()
    if database.raw_engine is not None:
        await database.raw_engine.dispose()
    logger.info("CMC R&D LIMS Dashboard 后端关闭")


app = FastAPI(
    title="CMC R&D LIMS Dashboard API",
    description="CMC 研发 LIMS 检验进度与考核看板后端（读 cmc_analytics.mart，写 cmc_analytics.dim）",
    version="0.2.0",
    lifespan=lifespan,
)

SLOW_API_MS = 500.0


@app.middleware("http")
async def api_telemetry_middleware(request: Request, call_next):
    """
    轻量匿名接口观测中间件：
    - 仅记录 FastAPI 路由模板（如 /api/v1/admin/employees/{employee_id}），严禁记录原始 URL 路径；
    - 仅记录白名单枚举/分桶参数、耗时、状态码与错误分类，严禁记录工号、姓名、IP、样品号、搜索词或堆栈；
    - 写入按日轮转 JSONL（自动清理 >30 天文件），不写业务数据库表。
    """
    raw_path = request.url.path
    if not raw_path.startswith("/api/v1/"):
        return await call_next(request)
    t0 = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    finally:
        dur_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        route = request.scope.get("route")
        route_tpl = getattr(route, "path", None)
        if not isinstance(route_tpl, str) or not route_tpl.startswith("/api/v1/"):
            route_tpl = "/api/v1/unmatched"
        if route_tpl not in ("/api/v1/health", "/api/v1/lims/telemetry/event"):
            q_meta = sanitize_query_meta(request.query_params)
            err_cls = classify_error(status_code)
            is_slow = dur_ms >= SLOW_API_MS
            log_fn = logger.warning if (is_slow or status_code >= 500) else logger.info
            log_fn(
                "api_access",
                method=request.method,
                route=route_tpl,
                status_code=status_code,
                error_class=err_cls,
                duration_ms=dur_ms,
                slow=is_slow,
                meta=q_meta,
            )
            write_telemetry_record(
                {
                    "kind": "api_access",
                    "method": request.method,
                    "route": route_tpl,
                    "status_code": status_code,
                    "error_class": err_cls,
                    "duration_ms": dur_ms,
                    "slow": is_slow,
                    "meta": q_meta,
                }
            )

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["*"],
    # refresh token 走 HttpOnly Cookie，跨端口（5130→8030）请求必须允许携带凭据
    allow_credentials=True,
)

app.add_exception_handler(LIMSException, lims_exception_handler)
app.include_router(api_router, prefix="/api/v1")
