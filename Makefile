.PHONY: help install lint fmt test cov seed verify run-auth run-ifs clean

PY := .venv/Scripts/python.exe
export PYTHONPATH := src

help:
	@echo "★ bootstrap 一键初始化（.env+建库+迁移+种子），新人从这里开始"
	@echo "★ dev       启动全部服务（9000/9001/9002/9004）"
	@echo "★ ci        跑完整质量门禁"
	@echo "install   安装依赖"
	@echo "lint      ruff + mypy"
	@echo "fmt       ruff format + fix"
	@echo "test      pytest"
	@echo "cov       带覆盖率"
	@echo "seed      初始化权限/角色/用户"
	@echo "doctor    检查 schema 漂移"
	@echo "migrate   alembic upgrade head"
	@echo "migrate-new m=\"...\"  生成迁移（autogenerate）"
	@echo "migrate-down  回滚一步"
	@echo "migrate-check 校验迁移与模型无差异"
	@echo "migrate-verify 临时库验证迁移可升可降"
	@echo "schema-sql  从模型生成 docs/sql/schema.sql"
	@echo "check-sql   校验 SQL 文档是否过期"
	@echo "verify-sql  临时库真执行并逐字段对账"
	@echo "reset-db  删表重建 + seed（仅开发）"
	@echo "init-db   建库(MySQL) + seed"
	@echo "verify    真实 HTTP 端到端验证"
	@echo "run-auth  起鉴权服务 :9001"
	@echo "run-ifs   起 IFS MCP Server :9004"
	@echo "run-gateway 起平台网关 :9000"
	@echo "web-build 构建前端"
	@echo "web-dev   前端热更新 :5173"

install:
	uv sync

lint:
	$(PY) -m ruff check src tests
	$(PY) -m mypy src

fmt:
	$(PY) -m ruff check src tests --fix
	$(PY) -m ruff format src tests

test:
	$(PY) -m pytest -q

cov:
	$(PY) -m pytest --cov=eap --cov-report=term-missing --cov-report=xml

doctor:
	$(PY) scripts/check_schema.py

# ---------- 迁移（生产唯一允许的结构变更方式）----------
migrate:
	$(PY) -m alembic upgrade head

migrate-new:
	@if [ -z "$(m)" ]; then echo "用法: make migrate-new m=\"add xxx column\""; exit 2; fi
	$(PY) -m alembic revision --autogenerate -m "$(m)"

migrate-down:
	$(PY) -m alembic downgrade -1

migrate-check:
	$(PY) -m alembic check

# 在临时库真跑 upgrade → 对账 → downgrade → upgrade，拦住"能升不能降"
migrate-verify:
	$(PY) scripts/verify_migrations.py

migrate-history:
	$(PY) -m alembic history --verbose

schema-sql:
	$(PY) scripts/gen_schema_sql.py

check-sql:
	$(PY) scripts/gen_schema_sql.py --check

verify-sql:
	$(PY) scripts/verify_schema_sql.py

reset-db:
	$(PY) scripts/reset_db.py

init-db:
	$(PY) scripts/create_db.py && $(PY) -m eap.db.seed

seed:
	$(PY) -m eap.db.seed

verify:
	$(PY) scripts/verify_flow.py

run-auth:
	$(PY) -m uvicorn eap.auth_service.app:app --port 9001 --reload

run-ifs:
	$(PY) -m uvicorn eap.servers.ifs.app:app --port 9004 --reload

run-gateway:
	$(PY) -m uvicorn eap.platform_gateway.app:app --port 9000 --reload

web-build:
	cd web && pnpm install && pnpm build

web-dev:
	cd web && pnpm dev

clean:
	rm -rf .pytest_cache .ruff_cache .mypy_cache data/*.db

# ---- 质量门禁（本地与 CI 同一套，见 scripts/ci.sh）----
ci: ## 跑完整门禁：ruff + format + pytest + schema 漂移 + 密钥扫描 + 前端 + 迁移往返
	bash scripts/ci.sh

ci-fast: ## 只跑 ruff + pytest（改动小的时候用）
	bash scripts/ci.sh --fast

hooks-install: ## 装本地 pre-commit 钩子（提交前自动跑 ruff + pytest）
	git config core.hooksPath .githooks
	@echo "已启用 .githooks/pre-commit（提交前跑 ci.sh --fast）"

# ---- 新人上手：克隆后三条命令 ----
bootstrap: ## 一键初始化（.env + 建库 + 迁移 + 种子 + 自检），幂等
	$(PY) scripts/bootstrap.py

bootstrap-dry: ## 只看会做什么，不改任何东西
	$(PY) scripts/bootstrap.py --dry-run

dev: ## 启动全部服务（Ctrl+C 一起停）
	$(PY) scripts/dev.py

dev-lan: ## 同上，但平台网关监听 0.0.0.0（同事可访问）
	$(PY) scripts/dev.py --lan
