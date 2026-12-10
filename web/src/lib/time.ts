/**
 * 时间显示统一入口。
 *
 * 背景（踩过的坑）：
 *   后端存/传的都是 UTC，但两种形态混着来：
 *     · 部分接口经 _iso() 处理 → "2026-10-31T03:55:22+00:00"（带时区）
 *     · 部分接口直接 isoformat → "2026-10-31T03:55:22"（不带时区）
 *   而 `new Date("...03:55:22")` 在 JS 里按**本地时间**解析，
 *   直接显示就比真实时间早 8 小时（东八区）。
 *
 * 所以：不要在各页面里 slice 字符串（那连时区都不转），一律走这里。
 */

const pad = (n: number) => String(n).padStart(2, "0");

/** 解析服务端时间：没有时区后缀的，按 UTC 处理。 */
export function toLocal(iso?: string | null): Date | null {
  if (!iso) return null;
  const hasTz = /[zZ]$|[+-]\d{2}:?\d{2}$/.test(iso);
  const d = new Date(hasTz ? iso : `${iso}Z`);
  return Number.isNaN(d.getTime()) ? null : d;
}

/**
 * 时间戳：今天只给「时:分」，跨天给「月-日 时:分」。
 * @param seconds 链路/日志类需要秒级精度
 */
export function formatTime(iso?: string | null, opts: { seconds?: boolean } = {}): string {
  const d = toLocal(iso);
  if (!d) return "";
  const now = new Date();
  const sameDay =
    d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}${opts.seconds ? `:${pad(d.getSeconds())}` : ""}`;
  return sameDay ? hm : `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}`;
}

/** 完整时间：YYYY-MM-DD HH:mm:ss（本地时区），用于详情/悬浮提示。 */
export function formatDateTime(iso?: string | null): string {
  const d = toLocal(iso);
  if (!d) return "";
  return (
    `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ` +
    `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
  );
}
