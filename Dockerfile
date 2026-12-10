# 多阶段构建：前端在 node 阶段构建，运行镜像里不带 node/pnpm
#
# 为什么分两阶段：
#   运行镜像装 node 只为跑一次 vite build，会让镜像大 200MB+，且多一堆 CVE。
#   部署机也因此不需要 node —— 这是"换一家公司能直接装"的前提之一。

ARG NODE_IMAGE=node:20-alpine
ARG PY_IMAGE=python:3.11-slim

# ---------- ① 前端 ----------
FROM ${NODE_IMAGE} AS web
WORKDIR /web

# 必须锁 pnpm 版本：corepack 会拉"当前最新"（实测拉到 pnpm 12），
# 而仓库锁文件是 pnpm 10 生成的 —— 主版本不同会导致依赖构建规则不一致（ERR_PNPM_IGNORED_BUILDS）。
# 用国内 registry 是因为境外源在本机只有 ~94B/s。
ARG PNPM_VERSION=10.33.0
ARG NPM_REGISTRY=https://registry.npmmirror.com
RUN npm config set registry "${NPM_REGISTRY}" \
    && npm install -g pnpm@${PNPM_VERSION} \
    && pnpm --version

# 先只拷锁文件：依赖没变时这层直接命中缓存，改代码不用重装依赖
COPY web/package.json web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY web/ ./
RUN pnpm build

# ---------- ② 运行 ----------
FROM ${PY_IMAGE} AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src

# 国内网络默认走清华源；海外部署可用 --build-arg PIP_INDEX_URL=https://pypi.org/simple
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

WORKDIR /app

COPY pyproject.toml ./
COPY src ./src
# 用 uv 装依赖：pip 的解析器在内存紧张时会段错误（本机实测 exit 139），uv 更轻更快
ENV UV_LINK_MODE=copy \
    UV_HTTP_TIMEOUT=120
RUN pip install -i "${PIP_INDEX_URL}" uv \
    && uv pip install --system --index-url "${PIP_INDEX_URL}" .

COPY alembic.ini ./
COPY alembic ./alembic
COPY scripts ./scripts
COPY --from=web /web/dist ./web/dist

# 非 root 运行：容器逃逸时影响面小
RUN useradd -m -u 10001 app \
    && mkdir -p /app/data /app/logs \
    && chown -R app:app /app
USER app

EXPOSE 9000 9001 9002 9004 9005

# 默认起平台网关；compose 里每个服务用 command 覆盖
CMD ["python", "-m", "uvicorn", "eap.platform_gateway.app:app", "--host", "0.0.0.0", "--port", "9000"]
