#!/usr/bin/env bash
#
# 唯一事实来源的质量门禁。本地、GitHub Actions、Gitee Go 都调它。
#
# 设计原则（踩过的坑换来的）：
#   1. **绝不用管道截断输出**。`cmd | tail` 会让 `$?` 变成 tail 的退出码，
#      真实失败被吞掉——这个坑已经吃过三次。
#   2. 分两档：A 档零外部依赖（任何机器都能跑），B 档需要数据库才跑。
#   3. 每一步都打印"开始/通过/失败"，失败即整体失败并给出行号定位。
#
# 用法：
#   bash scripts/ci.sh              # 全部（有 DB 就跑 B 档）
#   bash scripts/ci.sh --fast       # 只跑 ruff + 单测
#   SKIP_FRONTEND=1 bash scripts/ci.sh
#
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# ---- 解释器探测（Windows git-bash / Linux / macOS 都能跑）----
if [ -x "./.venv/Scripts/python.exe" ]; then
  PY="./.venv/Scripts/python.exe"
elif [ -x "./.venv/bin/python" ]; then
  PY="./.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY="python3"
else
  PY="python"
fi

FAST=0
[ "${1:-}" = "--fast" ] && FAST=1

FAILED=()
PASSED=()

step() {
  local name="$1"
  shift
  printf '\n\033[1m▶ %s\033[0m\n' "$name"
  if "$@"; then
    PASSED+=("$name")
    printf '\033[32m✓ %s\033[0m\n' "$name"
  else
    local code=$?
    FAILED+=("$name (exit $code)")
    printf '\033[31m✗ %s\033[0m\n' "$name"
    # 门禁失败即停：带病继续跑完只会让人误以为"只有一个小问题"
    summary
    exit "$code"
  fi
}

summary() {
  printf '\n\033[1m================ CI 汇总 ================\033[0m\n'
  local i
  for i in "${PASSED[@]}"; do printf '  \033[32m✓\033[0m %s\n' "$i"; done
  if [ ${#FAILED[@]} -gt 0 ]; then
    for i in "${FAILED[@]}"; do printf '  \033[31m✗\033[0m %s\n' "$i"; done
    printf '\033[31m结果：失败\033[0m\n'
  else
    printf '\033[32m结果：全部通过（%d 项）\033[0m\n' "${#PASSED[@]}"
  fi
}

echo "解释器：$PY"
"$PY" -V

# ================= A 档：零外部依赖 =================
step "静态检查 ruff" "$PY" -m ruff check src tests scripts
step "格式检查 ruff format" "$PY" -m ruff format --check src tests scripts
step "单元/集成测试 pytest" "$PY" -m pytest -q
step "SQL 文档漂移检查" env PYTHONPATH=src "$PY" scripts/gen_schema_sql.py --check

# 敏感信息扫描：只扫"不该出现"的高危形态，避免误报示例里的占位符
scan_secrets() {
  local hits
  hits=$(git grep -nE "(sk-[A-Za-z0-9]{24,}|BEGIN (RSA|OPENSSH|EC) PRIVATE KEY|AKIA[0-9A-Z]{16})" \
      -- ':!*.md' ':!docs' ':!*example*' ':!tests' 2>/dev/null || true)
  if [ -n "$hits" ]; then
    printf '发现疑似明文密钥：\n%s\n' "$hits"
    return 1
  fi
  return 0
}

if [ $FAST -eq 0 ]; then
  step "敏感信息扫描" scan_secrets
fi

# 前端：有 node_modules 才跑（CI 里先装依赖）
if [ $FAST -eq 0 ] && [ -z "${SKIP_FRONTEND:-}" ] && [ -d web/node_modules ]; then
  step "前端类型检查与构建" bash -c "cd web && pnpm build"
fi

# ================= B 档：需要数据库 =================
# 没有可用 DB 时跳过（并明确说明），而不是让 CI 红着却看不出原因
db_reachable() {
  "$PY" - <<'PYEOF'
import os, socket, sys
url = os.environ.get("EAP_DB__URL", "")
if not url:
    # 没显式配置就探测默认端口，避免误连生产库
    try:
        with socket.create_connection(("127.0.0.1", 3306), timeout=1):
            print("127.0.0.1:3306 可达")
    except OSError:
        print("无数据库，跳过 B 档")
        sys.exit(1)
PYEOF
}

if [ $FAST -eq 1 ]; then
  printf '\n\033[33m! 快速模式：跳过 B 档（Alembic 一致性 / 迁移往返）\033[0m\n'
elif db_reachable; then
  step "Alembic 与模型一致性" env PYTHONPATH=src "$PY" -m alembic check
  step "迁移往返验证" env PYTHONPATH=src "$PY" scripts/verify_migrations.py
else
  printf '\n\033[33m! 跳过 B 档（Alembic 一致性 / 迁移往返）：没有可用数据库\033[0m\n'
fi

summary
