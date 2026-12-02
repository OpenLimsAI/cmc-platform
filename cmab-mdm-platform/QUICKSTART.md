# MDM Mac 日常启动指南

Mac 前后端原生运行，PostgreSQL/Redis 保留现有 Docker 容器；Linux 使用既有原生部署流程。当前本地库含真实业务数据，日常启动不执行初始化、seed 或数据库重置。详细设计与变更记录以 README 为准。

## 依赖及配置

```bash
(cd backend && uv sync --frozen --extra dev --python 3.12)
(cd frontend && pnpm install --frozen-lockfile)
```

本机生效配置为 `.local/mac/backend-env.json`，权限 600，Git 忽略。首次迁入用 `make local-prepare`，需要原后端容器仍运行；已有配置会校验并保留。迁入沿用原身份/密钥/策略，只转换容器连接地址。全新机器由负责人配置连接与密钥，不假定现有库为空；不要覆盖现有配置。

## 启停和访问

```bash
make local-start
make local-status
make local-restart
make local-stop
```

以上仅管理两个 `com.qingcheng.cmab-mdm.backend/frontend` LaunchAgent，不停止数据库或 Redis。前后端固定监听 127.0.0.1:18000/15173，冲突报错；数据库/Redis 仍使用既有 15432/16379。

访问统一门户 `http://localhost:5100/mdm/`；API 健康 `http://localhost:5100/mdm/api/v1/health`。实际列表以已有数据为准，不要求出现演示物质或固定数量。

## 日常验证及维护

```bash
make logs-be
make logs-fe
make lint-fe
(cd frontend && pnpm build)
# 首次准备隔离工具镜像
docker compose -f deploy/docker-compose.dev.yml build backend
make test-be
# 针对性测试也通过相同隔离入口
make test-be TEST_ARGS='tests/test_db_release.py -q'
make db-status
```

后端测试使用一次性容器、独立 `cmab_test`、测试服务8001及Redis db15；凭据由本机私密配置传递，不依赖已删除的常驻应用容器。不要在宿主直接 pytest，`make test-be-dev` 已禁止。

数据库结构需要升级时使用 `make migrate`（预检、停原生后端、备份现有容器数据库、显式 Alembic 迁移、字段/计数核验及恢复）。本次运行方式切换不需要迁移，不能重跑 seed 或重置库。Linux 不在本机启停命令作用范围内。
