"""备份 / 恢复 `.env` 里的凭据（加密后再落盘）。

为什么需要它：
    换机器时唯一不在 git 里的就是 `.env`，而里面 `EAP_SECURITY__SECRET_KEY`
    一旦丢失，库里所有加密凭据（模型 Key、应用 API Key）全部作废，只能重录。
    单纯复制明文 `.env` 又太危险（U 盘、网盘、微信传文件都等于泄露）。

做法：
    口令派生密钥（scrypt）→ AES-256-GCM 加密 → 单文件备份。
    备份文件里只有密文与 KDF 参数，没有明文；口令不落盘、不进命令行历史
    （优先用环境变量 EAP_BACKUP_PASSPHRASE 或交互输入）。

用法：
    # 备份（默认写到 ~/eap-secrets-backup/，仓库之外）
    python scripts/backup_secrets.py
    python scripts/backup_secrets.py --out D:/safe/eap-2026.eapbak

    # 恢复（新机器上，把备份拷过去后）
    python scripts/backup_secrets.py --restore D:/safe/eap-2026.eapbak --out .env

设计取舍：
    · 默认写到仓库外，并给文件加 `.eapbak` 后缀 + 写进 .gitignore —— 从机制上防误提交
    · 备份文件内含明文 SHA-256，恢复时校验，防止"解出来是半截文件却没人发现"
    · 不带 `--yes` 时恢复会二次确认，避免覆盖掉新机器上已经配好的 .env
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import json
import os
import secrets
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV = ROOT / ".env"
DEFAULT_BACKUP_DIR = Path.home() / "eap-secrets-backup"
SUFFIX = ".eapbak"

KDF = {"name": "scrypt", "n": 2**14, "r": 8, "p": 1, "dklen": 32}


def _passphrase(from_env: bool) -> str:
    if from_env:
        val = os.environ.get("EAP_BACKUP_PASSPHRASE", "")
        if not val:
            raise SystemExit("环境变量 EAP_BACKUP_PASSPHRASE 为空")
        return val
    p1 = getpass.getpass("备份口令（不会回显，请自行保管）：")
    if len(p1) < 8:
        raise SystemExit("口令太短（至少 8 位）")
    p2 = getpass.getpass("再输一次：")
    if p1 != p2:
        raise SystemExit("两次输入不一致")
    return p1


def _derive(passphrase: str, salt: bytes) -> bytes:
    return hashlib.scrypt(
        passphrase.encode("utf-8"),
        salt=salt,
        n=KDF["n"],
        r=KDF["r"],
        p=KDF["p"],
        dklen=KDF["dklen"],
    )


def encrypt(plain: bytes, passphrase: str) -> dict:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(12)
    key = _derive(passphrase, salt)
    ct = AESGCM(key).encrypt(nonce, plain, None)
    return {
        "version": 1,
        "created_at": datetime.now(UTC).isoformat(),
        "host": os.environ.get("COMPUTERNAME", ""),
        "kdf": KDF,
        "salt": base64.b64encode(salt).decode(),
        "nonce": base64.b64encode(nonce).decode(),
        "sha256": hashlib.sha256(plain).hexdigest(),
        "ciphertext": base64.b64encode(ct).decode(),
    }


def decrypt(blob: dict, passphrase: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt = base64.b64decode(blob["salt"])
    nonce = base64.b64decode(blob["nonce"])
    key = _derive(passphrase, salt)
    try:
        plain = AESGCM(key).decrypt(nonce, base64.b64decode(blob["ciphertext"]), None)
    except Exception as exc:  # InvalidTag：口令错或文件被改，两种情况都要说人话
        raise SystemExit(f"解密失败：口令不正确，或备份文件已损坏（{type(exc).__name__}）") from exc
    expect = blob.get("sha256")
    if expect and hashlib.sha256(plain).hexdigest() != expect:
        raise SystemExit("解密成功但内容校验失败（文件可能被截断或篡改）")
    return plain


def _key_names(plain: bytes) -> list[str]:
    """只取键名（绝不在终端打印值）。"""
    names: list[str] = []
    for line in plain.decode("utf-8", "replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        names.append(stripped.split("=", 1)[0].strip())
    return names


def cmd_backup(a: argparse.Namespace) -> int:
    src = Path(a.env)
    if not src.exists():
        raise SystemExit(f"找不到 {src}")
    plain = src.read_bytes()
    if not plain.strip():
        raise SystemExit(f"{src} 是空文件")

    # 先自检：能解回去才算备份成功（不做"看起来写成功了"的备份）
    passphrase = _passphrase(a.from_env)
    blob = encrypt(plain, passphrase)
    if decrypt(blob, passphrase) != plain:
        raise SystemExit("自检失败：加密结果无法还原，已中止")

    if a.out:
        out = Path(a.out)
    else:
        DEFAULT_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        out = DEFAULT_BACKUP_DIR / f"eap-secrets-{stamp}{SUFFIX}"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(blob, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(out, 0o600)
    except OSError:
        pass

    keys = _key_names(plain)
    print(f"已备份 {len(keys)} 个配置项 → {out}")
    print("包含的键（仅键名，不含值）：" + ", ".join(sorted(keys)))
    print(f"SHA-256 {blob['sha256'][:16]}… · 口令丢失则该文件不可恢复")
    print("\n⚠️ 把这个文件和口令分别保管：文件放安全位置，口令记在密码管理器里。")
    print("⚠️ 不要提交进 git（.gitignore 已忽略 *.eapbak）。")
    return 0


def cmd_restore(a: argparse.Namespace) -> int:
    src = Path(a.restore)
    if not src.exists():
        raise SystemExit(f"找不到备份文件 {src}")
    blob = json.loads(src.read_text(encoding="utf-8"))
    if blob.get("version") != 1:
        raise SystemExit(f"不支持的备份格式：{blob.get('version')}")
    passphrase = _passphrase(a.from_env)
    plain = decrypt(blob, passphrase)

    out = Path(a.out or DEFAULT_ENV)
    if out.exists() and not a.yes:
        ans = input(f"{out} 已存在，覆盖？(yes/NO) ").strip().lower()
        if ans != "yes":
            print("已取消")
            return 1
    out.write_bytes(plain)
    try:
        os.chmod(out, 0o600)
    except OSError:
        pass
    keys = _key_names(plain)
    print(f"已恢复 {len(keys)} 个配置项 → {out}")
    print(f"（备份创建于 {blob.get('created_at')}，来源机器 {blob.get('host') or '未知'}）")
    print("下一步：python scripts/service.py start；再跑 export_prompts.py --check 验证提示词一致。")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="加密备份/恢复 .env 凭据")
    ap.add_argument("--env", default=str(DEFAULT_ENV), help="要备份的 .env 路径")
    ap.add_argument("--out", default="", help="备份输出路径（默认 ~/eap-secrets-backup/）")
    ap.add_argument("--restore", default="", help="从备份文件恢复")
    ap.add_argument("--yes", action="store_true", help="恢复时覆盖已有文件不再确认")
    ap.add_argument("--from-env", action="store_true", help="口令从 EAP_BACKUP_PASSPHRASE 读（非交互/自动化）")
    a = ap.parse_args()
    return cmd_restore(a) if a.restore else cmd_backup(a)


if __name__ == "__main__":
    sys.exit(main())
