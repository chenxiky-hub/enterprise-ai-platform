#!/usr/bin/env bash
# 在 Linux 上一键部署 Dify（社区版），并把模型指向本平台网关。
#
# 用法：
#   bash scripts/deploy_dify.sh                       # 默认端口 8080，目录 /opt/dify
#   bash scripts/deploy_dify.sh --port 8080 --dir /data/dify
#   bash scripts/deploy_dify.sh --gateway http://172.21.17.180:9000 --key sk-eap-xxx
#
# 前提：docker + docker compose 已装；能访问 GitHub（或已把 Dify 源码放到 --dir）。
set -euo pipefail

PORT=8080
DIR=/opt/dify
GATEWAY=""
APIKEY=""
NOMODEL=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --port) PORT="$2"; shift 2 ;;
    --dir) DIR="$2"; shift 2 ;;
    --gateway) GATEWAY="$2"; shift 2 ;;
    --key) APIKEY="$2"; shift 2 ;;
    --no-model) NOMODEL=1; shift ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "未知参数：$1"; exit 1 ;;
  esac
done

say() { printf '\033[36m▶ %s\033[0m\n' "$*"; }
ok()  { printf '\033[32m✓ %s\033[0m\n' "$*"; }
die() { printf '\033[31m✗ %s\033[0m\n' "$*" >&2; exit 1; }

# ---------- 1. 依赖检查 ----------
command -v docker >/dev/null || die "未装 docker"
docker compose version >/dev/null 2>&1 || die "缺少 docker compose（v2）"
docker info >/dev/null 2>&1 || die "docker 守护进程不可用（没启动或当前用户无权限）"
ok "docker $(docker --version | awk '{print $3}' | tr -d ,)"

# ---------- 2. 取源码 ----------
if [[ -f "$DIR/docker/docker-compose.yaml" ]]; then
  ok "已有 Dify 源码：$DIR"
else
  say "拉取 Dify 源码到 $DIR（约 50MB）"
  mkdir -p "$(dirname "$DIR")"
  git clone --depth 1 https://github.com/langgenius/dify.git "$DIR" \
    || die "git clone 失败。可手动下载 zip 解压到 $DIR 后重跑本脚本"
fi

cd "$DIR/docker"

# ---------- 3. 配置 ----------
if [[ ! -f .env ]]; then
  cp .env.example .env
fi

# 端口（避免和平台 9000-9005 冲突）
if grep -q '^EXPOSE_NGINX_PORT=' .env; then
  sed -i "s|^EXPOSE_NGINX_PORT=.*|EXPOSE_NGINX_PORT=$PORT|" .env
else
  echo "EXPOSE_NGINX_PORT=$PORT" >> .env
fi

# 密钥：首次生成后不再改（改了会导致已存凭据解不开）
if ! grep -q '^SECRET_KEY=.\+' .env; then
  SK=$(openssl rand -base64 42 2>/dev/null || head -c 42 /dev/urandom | base64)
  sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$SK|" .env
  ok "已生成 SECRET_KEY"
fi

ok "端口 $PORT，配置目录 $DIR/docker/.env"

# ---------- 4. 起服务 ----------
say "启动容器（首次会拉约 10GB 镜像，国内建议先配镜像加速器）"
docker compose up -d

say "等待 Dify 就绪（最多 5 分钟）"
for i in $(seq 1 60); do
  if curl -sf "http://127.0.0.1:$PORT/console/api/system-features" >/dev/null 2>&1; then
    ok "Dify 已就绪（${i}0s）"
    break
  fi
  sleep 5
  [[ $i -eq 60 ]] && die "超时未就绪，看日志：cd $DIR/docker && docker compose logs -f api"
done

# ---------- 5. 打印后续步骤 ----------
cat <<EOF

$(printf '\033[36m▶ 下一步（Dify 界面）\033[0m')

1) 打开 http://<本机IP>:$PORT  初始化管理员账号

2) 设置模型供应商（**关键**：必须指向本平台网关，否则适配器拒绝启动）
   设置 → 模型供应商 → OpenAI-API-compatible
     Base URL : ${GATEWAY:-http://<平台地址>:9000}/v1
     API Key  : ${APIKEY:-<平台虚拟Key，sk-eap-...>}
     模型名称  : deepseek-v4-flash

3) 建工作流并发布
   工作室 → 创建应用 → 工作流 → 开始 → LLM → 结束 → 发布
   左侧「访问 API」复制 App Key（app- 开头）

4) 回平台填写 .env 并重启
   EAP_DIFY__API_BASE=http://<本机IP>:$PORT/v1
   EAP_DIFY__API_KEY=<刚复制的 App Key>
   EAP_DIFY__MODEL_VIA_GATEWAY=true
   EAP_DIFY__DEFAULT_WORKFLOW=<工作流名>
   → python scripts/dev.py --lan   （会自动多起 9005）

5) MCP → 发布服务：地址 http://<本机IP>:9005/mcp，鉴权 none

注意：Dify 的 .env 里有 SECRET_KEY，**别提交 git**；整套数据在
$DIR/docker/volumes/，备份这个目录即可。
EOF
