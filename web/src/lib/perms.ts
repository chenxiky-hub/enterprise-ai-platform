/**
 * 前端权限判断：与后端 `eap.security.rbac.matches` 保持同口径。
 *
 * 支持三种命中方式：
 *   1. 全局通配 `*`
 *   2. 精确匹配权限码
 *   3. 域级通配（`admin:*` 命中 `admin:org:write`）
 *
 * 为什么不各处写 `perms.includes(...)`：域级通配容易被漏掉，
 * 结果是后端放行、前端不显示入口——用户以为功能没做。
 */
export function hasPerm(permissions: string[] | undefined | null, code: string): boolean {
  if (!permissions?.length) return false;
  if (permissions.includes("*") || permissions.includes(code)) return true;
  const domain = code.split(":", 1)[0];
  return permissions.includes(`${domain}:*`);
}

/** 超级管理员判定：用于"全部权限"这类展示，不用于具体接口判断。 */
export function isSuper(permissions: string[] | undefined | null): boolean {
  return Boolean(permissions?.includes("*"));
}
