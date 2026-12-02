.PHONY: help up down logs logs-be logs-fe migrate db-status seed reset-db test-be test-be-dev lint-be lint-fe gen-types docs-extract docs-check backup restore check-schema

COMPOSE := docker compose -f deploy/docker-compose.dev.yml
NATIVE := python3 scripts/mac_services.py
TOOLS := $(NATIVE) exec -- docker compose -f "$(CURDIR)/deploy/docker-compose.dev.yml" run --rm --no-deps -T backend

help:
	@echo "CMAB MDM Portal - 常用命令"
	@echo ""
	@echo "  make up / down   启停 Mac 原生前后端（数据库/Redis 保持不动）"
	@echo "  make local-status / local-restart   查看 / 重启 Mac 前后端"
	@echo "  make logs        查看所有日志"
	@echo "  make logs-be     仅看后端日志"
	@echo "  make logs-fe     仅看前端日志"
	@echo "  make migrate     Mac 业务库预检、备份、迁移、验收（不操作 Linux）"
	@echo "  make db-status   只读检查 Mac 业务库版本和设备字段"
	@echo "  make seed        加载种子数据（仅 baseline：权限/角色/用户/示例 substance）"
	@echo "  make seed-demo   加载 baseline + 演示数据集（项目/里程碑/团队/跨域绑定，幂等）"
	@echo "  make reset-db    重置数据库（⚠️ 删除全部数据）"
	@echo "  make shell-be    进入带本机配置的后端 shell（Python 用 .venv/bin/python）"
	@echo "  make shell-db    进入数据库 psql"
	@echo "  make test-be     运行后端测试"
	@echo "  make lint-be     后端代码检查"
	@echo "  make lint-fe     前端代码检查"
	@echo "  make gen-types   从后端 OpenAPI 生成前端 TS 类型"
	@echo ""
	@echo "  make docs-extract 从 V1.1+ docx 派生 markdown（双轨同步）"
	@echo "  make docs-check   校验 markdown 与 docx 一致性（CI 门禁）"
	@echo ""
	@echo "  make backup      跑 pg_dump（dev 写到 backups/ 目录）"
	@echo "  make restore F=<dump>  从 backups/F 恢复（dev 测试用）"
	@echo ""
	@echo "  make check-schema 对比 DB schema 与 V1.1 DM 设计基线（CSV CI 门禁）"

up:
	$(NATIVE) start
	@echo ""
	@echo "✓ 服务已启动"
	@echo "  前端：       http://localhost:15173"
	@echo "  后端：       http://localhost:18000"
	@echo "  API 文档：   http://localhost:18000/api/v1/docs"

down:
	$(NATIVE) stop

.PHONY: local-prepare local-start local-stop local-restart local-status
local-prepare:
	$(NATIVE) prepare
local-start: up
local-stop: down
local-restart:
	$(NATIVE) restart
local-status:
	$(NATIVE) status

.PHONY: test-mac-services
test-mac-services:
	python3 scripts/test_mac_services.py

logs:
	tail -n 100 -f .local/mac/logs/*.log

logs-be:
	tail -n 100 -f .local/mac/logs/backend.*.log

logs-fe:
	tail -n 100 -f .local/mac/logs/frontend.*.log

migrate:
	bash scripts/upgrade_local_db.sh

db-status:
	$(NATIVE) exec -- .venv/bin/python -m app.scripts.db_release --environment mac --expected-host 127.0.0.1 --expected-port 15432 --expected-database cmab_mdm --counts

seed:
	$(NATIVE) exec -- .venv/bin/python -m app.scripts.seed_data

seed-demo:
	$(NATIVE) exec -- .venv/bin/python -m app.scripts.seed_data --demo

reset-db:
	@echo "⚠️ 这将删除所有数据。3 秒后开始..."
	@sleep 3
	$(COMPOSE) down -v
	$(COMPOSE) up -d postgres redis
	@sleep 5
	$(COMPOSE) up -d --build backend frontend
	@sleep 5
	$(COMPOSE) exec backend alembic upgrade head
	$(COMPOSE) exec backend python -m app.scripts.seed_data
	@echo "✓ 数据库已重置并加载种子数据"

shell-be:
	$(NATIVE) exec -- bash

shell-db:
	$(COMPOSE) exec postgres psql -U cmab_app -d cmab_mdm

test-be:
	$(TOOLS) bash scripts/run_tests.sh -v $(TEST_ARGS)

# 禁止通过原生/容器开发服务运行 pytest；保留旧命令名以明确拒绝误用。
test-be-dev:
	@echo "禁止在真实开发库运行测试；请使用 make test-be（隔离 cmab_test）"; exit 1

lint-be:
	$(TOOLS) ruff check .
	$(TOOLS) mypy app

lint-fe:
	cd frontend && pnpm lint

gen-types:
	cd frontend && pnpm gen:api

# ============== 双轨文档同步 ==============
# docx 是源（签字定稿、Word 修订模式追踪）；markdown 由 docx 自动派生。
# markdown 不能手工修改；CI 通过 docs-check 强制一致性。
docs-extract:
	@python3 scripts/docs/extract_md.py

docs-check:
	@python3 scripts/docs/check_consistency.py

# ============== 备份 / 恢复（P4.B-6） ==============
# dev 模式无 /backups 挂载，pg_dump 写到容器 /tmp 再 docker cp 出来；prod 走 backup_db.sh
backup:
	@mkdir -p backups
	@TS=$$(date -u +"%Y%m%d_%H%M") && \
	  $(COMPOSE) exec -T postgres pg_dump -U postgres -d cmab_mdm -F c -Z 6 -f "/tmp/cmab_mdm_$$TS.dump" && \
	  docker cp cmab-mdm-postgres:/tmp/cmab_mdm_$$TS.dump backups/ && \
	  $(COMPOSE) exec -T postgres rm -f /tmp/cmab_mdm_$$TS.dump && \
	  echo "✓ 备份完成：backups/cmab_mdm_$$TS.dump"

# ============== JWT 密钥生成（Phase 5.C / ARCH2） ==============
# 默认输出 deploy/jwt/jwt_{private,public}.pem；私钥 600 权限
jwt-keys:
	@bash scripts/gen_jwt_keys.sh

# ============== schema 一致性 CI 门禁（P4.D-3） ==============
# 使用本机生效配置只读检查，不依赖常驻后端容器
check-schema:
	DM_MD_OVERRIDE="$(CURDIR)/docs/CMAB_MDM_Portal_数据模型设计文档_V1_1.md" \
	    $(NATIVE) exec -- .venv/bin/python -B "$(CURDIR)/scripts/csv/check_schema_alignment.py"

restore:
	@if [ -z "$(F)" ]; then echo "用法：make restore F=<dump-file>（在 backups/ 下）"; exit 1; fi
	@if [ ! -s "backups/$(F)" ]; then echo "ERROR：backups/$(F) 不存在或为空"; exit 2; fi
	@docker cp "backups/$(F)" cmab-mdm-postgres:/tmp/restore.dump
	@$(COMPOSE) exec -T postgres psql -U postgres -d postgres -c \
	    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'cmab_mdm' AND pid <> pg_backend_pid();" >/dev/null
	@$(COMPOSE) exec -T postgres psql -U postgres -d postgres -c "DROP DATABASE IF EXISTS cmab_mdm;"
	@$(COMPOSE) exec -T postgres psql -U postgres -d postgres -c "CREATE DATABASE cmab_mdm WITH ENCODING='UTF8';"
	@$(COMPOSE) exec -T postgres pg_restore -U postgres -d cmab_mdm --no-owner --no-privileges /tmp/restore.dump
	@$(COMPOSE) exec -T postgres rm -f /tmp/restore.dump
	@echo "✓ 恢复完成。建议跑 make test-be 验证完整性"
