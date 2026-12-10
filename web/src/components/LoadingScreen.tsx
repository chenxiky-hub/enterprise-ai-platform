import { useEffect, useState } from "react";

/**
 * 应用内加载页（React 已挂载之后）。
 *
 * 为什么需要它，而不是一个转圈图标：
 *   登录/换票/取权限加起来可能 1–3 秒。这段时间如果只转个圈，
 *   用户不知道在等什么，会去按刷新——刷新在换票流程里是"票据作废"。
 *
 * 所以：**说清在哪一步、还要等什么、等太久该怎么办。**
 */

export type LoadStage = "boot" | "dingtalk" | "feishu" | "perms";

const STEPS: Record<LoadStage, { title: string; steps: string[]; active: number }> = {
  boot: { title: "正在恢复登录状态", steps: ["校验登录凭证", "读取权限", "进入工作台"], active: 0 },
  dingtalk: { title: "正在完成钉钉登录", steps: ["验证钉钉授权", "同步账号信息", "读取权限"], active: 1 },
  feishu: { title: "正在完成飞书登录", steps: ["验证飞书授权", "匹配平台账号", "读取权限"], active: 1 },
  perms: { title: "正在加载权限", steps: ["校验登录凭证", "读取权限", "进入工作台"], active: 1 },
};

export function LoadingScreen({ stage }: { stage: LoadStage }) {
  const [slow, setSlow] = useState(false);
  const meta = STEPS[stage];

  useEffect(() => {
    setSlow(false);
    const t = window.setTimeout(() => setSlow(true), 6000);
    return () => window.clearTimeout(t);
  }, [stage]);

  return (
    <div className="grid h-full place-items-center px-6">
      <div className="flex w-full max-w-[280px] flex-col items-center gap-3">
        <div className="grid size-11 place-items-center rounded-xl bg-brand text-[15px] font-semibold text-white shadow-lg shadow-brand/25">
          EAP
        </div>

        <div className="text-[13px] font-semibold">{meta.title}</div>

        <div className="h-[3px] w-32 overflow-hidden rounded-full bg-accent">
          <div className="animate-progress h-full rounded-full bg-brand" />
        </div>

        <div className="mt-1 w-full space-y-1.5">
          {meta.steps.map((s, i) => (
            <div
              key={s}
              className={`flex items-center gap-2 text-[11px] ${
                i < meta.active
                  ? "text-muted-foreground"
                  : i === meta.active
                    ? "text-foreground"
                    : "text-muted-foreground/50"
              }`}
            >
              <span
                className={`grid size-3.5 place-items-center rounded-full border text-[8px] ${
                  i < meta.active
                    ? "border-emerald-500 text-emerald-600"
                    : i === meta.active
                      ? "border-brand text-brand"
                      : "border-muted-foreground/30"
                }`}
              >
                {i < meta.active ? "✓" : i + 1}
              </span>
              {s}
            </div>
          ))}
        </div>

        {slow && (
          <div className="mt-1 text-center text-[10.5px] leading-relaxed text-amber-600">
            网络较慢，仍在进行…
            <br />
            若持续无响应，请勿反复刷新（会让登录票据作废）
          </div>
        )}
      </div>
    </div>
  );
}
