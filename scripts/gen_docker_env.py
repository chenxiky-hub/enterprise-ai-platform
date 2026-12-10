#!/usr/bin/env python
"""生成 docker 部署用的 .env（自动填两个随机密钥，只留模型 Key 给人填）。

为什么需要它：
  平台有三处"必须自己生成、又必须记住"的密钥，手工填极易漏：
    EAP_SECURITY__SECRET_KEY   加密厂商 Key（换了旧密钥就解不开）
    EAP_AUTH__JWT_SECRET       签发登录令牌（漏了 staging/prod 直接拒绝启动）
    MYSQL_ROOT_PASSWORD        数据库口令
  漏一个的表现是"容器起不来"，而错误信息不会告诉你怎么生成。

用法：
    python scripts/gen_docker_env.py            # 生成 .env（已存在则只补缺失项）
    python scripts/gen_docker_env.py --force    # 覆盖重写（旧密钥会丢，慎用）
"""

from __future__ import annotations

import argparse
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV = ROOT / ".env"

TEMPLATE = """# 由 scripts/gen_docker_env.py 生成（{ts}）
# 注意：EAP_SECURITY__SECRET_KEY 换掉后，库里已存的厂商 Key / MCP 凭据将无法解密。

EAP_ENVIRONMENT={environment}

# ---- 必填：两个密钥（已自动生成，换机器请一并带走）----
EAP_SECURITY__SECRET_KEY={secret_key}
EAP_AUTH__MODE=hs256
EAP_AUTH__JWT_SECRET={jwt_secret}

# ---- 必填：模型接入（填 Key 即可；厂商不同就改 BASE_URL 与 MODEL_MAP）----
EAP_CHAT__PROVIDER=openai
EAP_CHAT__BASE_URL={chat_base}
EAP_CHAT__API_KEY={chat_key}
EAP_CHAT__MODEL_MAP={model_map}

# ---- 数据库（compose 会覆盖 HOST/PORT，这里只管口令）----
MYSQL_ROOT_PASSWORD={mysql_pw}

# ---- 可选 ----
EAP_HTTP_PORT={http_port}
# Dify 接入（不接就留空）
EAP_DIFY__API_BASE=
EAP_DIFY__API_KEY=
EAP_DIFY__CONSOLE_EMAIL=
EAP_DIFY__CONSOLE_PASSWORD=
"""

DEFAULTS = {
    "environment": "staging",
    "chat_base": "https://api.deepseek.com/v1",
    "chat_key": "",
    "model_map": '{"default":"deepseek-chat","fast":"deepseek-chat","strong":"deepseek-reasoner"}',
    "http_port": "9000",
}


def parse_existing(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="生成 docker 部署用 .env")
    ap.add_argument("--force", action="store_true", help="覆盖已有 .env（会换掉密钥）")
    a = ap.parse_args()

    existing: dict[str, str] = {}
    if ENV.exists() and not a.force:
        existing = parse_existing(ENV.read_text(encoding="utf-8"))

    values = {**DEFAULTS}
    # 已有值优先保留：重复执行不会把密钥换掉（换了旧数据解不开）
    for k, v in existing.items():
        key = {
            "EAP_SECURITY__SECRET_KEY": "secret_key",
            "EAP_AUTH__JWT_SECRET": "jwt_secret",
            "EAP_CHAT__BASE_URL": "chat_base",
            "EAP_CHAT__API_KEY": "chat_key",
            "EAP_CHAT__MODEL_MAP": "model_map",
            "EAP_HTTP_PORT": "http_port",
            "MYSQL_ROOT_PASSWORD": "mysql_pw",
            "EAP_ENVIRONMENT": "environment",
        }.get(k)
        if key:
            values[key] = v

    values.setdefault("secret_key", secrets.token_urlsafe(48))
    values.setdefault("jwt_secret", secrets.token_urlsafe(48))
    values.setdefault("mysql_pw", secrets.token_urlsafe(18))
    for k in ("secret_key", "jwt_secret", "mysql_pw"):
        values.setdefault(k, "")
    values["secret_key"] = values.get("secret_key") or secrets.token_urlsafe(48)
    values["jwt_secret"] = values.get("jwt_secret") or secrets.token_urlsafe(48)
    values["mysql_pw"] = values.get("mysql_pw") or secrets.token_urlsafe(18)

    from datetime import datetime

    content = TEMPLATE.format(ts=datetime.now().strftime("%Y-%m-%d %H:%M"), **values)
    ENV.write_text(content, encoding="utf-8", newline="\n")

    print(f"已写入 {ENV}")
    print("  密钥已自动生成（EAP_SECURITY__SECRET_KEY / EAP_AUTH__JWT_SECRET / MYSQL_ROOT_PASSWORD）")
    if not values.get("chat_key"):
        print("\n⚠️ 还差一步：在 .env 里填 EAP_CHAT__API_KEY")
    print("\n下一步：")
    print("  docker compose up -d")
    print(f"  curl http://localhost:{values.get('http_port', '9000')}/healthz")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
