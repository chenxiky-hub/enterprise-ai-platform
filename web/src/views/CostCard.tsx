import { useCallback, useEffect, useState } from "react";
import { Coins, Loader2, Pencil } from "lucide-react";
import { api } from "../api/client";
import type { CostSummaryResp, PriceItem } from "../api/types";

/**
 * 成本卡片：总成本 / 单位成本 / 未配价比。
 *
 * 为什么把"未配价"放在最显眼的位置：
 *   只配了部分模型的价，总成本会低得离谱。如果不暴露未配价笔数，
 *   看板上会出现一个"看起来在省钱"的假象——那比没有成本数据更糟。
 */
export function CostCard({ token, days = 30 }: { token: string; days?: number }) {
  const [data, setData] = useState<CostSummaryResp | null>(null);
  const [prices, setPrices] = useState<PriceItem[]>([]);
  const [unpriced, setUnpriced] = useState<string[]>([]);
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");
  const [editing, setEditing] = useState("");
  const [help, setHelp] = useState(false);

  const load = useCallback(async () => {
    try {
      const [c, p] = await Promise.all([api.costSummary(token, days), api.modelPrices(token)]);
      setData(c);
      setPrices(p.items);
      setUnpriced(p.unpriced_models);
    } catch (e) {
      setErr((e as Error).message);
    }
  }, [token, days]);

  useEffect(() => {
    void load();
  }, [load]);

  const save = async (modelId: string, inputVal: string, outputVal: string, note: string) => {
    const inp = Number(inputVal);
    const out = Number(outputVal);
    if (!(inp >= 0) || !(out >= 0)) {
      setErr("单价必须是非负数字");
      return;
    }
    try {
      const r = await api.addModelPrice(token, {
        model_id: modelId,
        input_per_mtok: inp,
        output_per_mtok: out,
        note,
      });
      setMsg(r.note);
      setEditing("");
      await load();
    } catch (e) {
      setErr((e as Error).message);
    }
  };

  // 列表读取失败只显示一条红色提示，不能把整张卡片顶掉——
  // 否则"价格其实保存成功了、界面却只剩报错"，用户会以为没保存。
  if (!data) {
    return (
      <div className="flex items-center gap-2 rounded-lg border bg-card p-3 text-[11px] text-muted-foreground">
        <Loader2 size={12} className="animate-spin" /> 读取成本…
      </div>
    );
  }

  const priceMap = new Map(prices.map((p) => [p.model_id, p]));
  const allModels = [...new Set([...prices.map((p) => p.model_id), ...unpriced])];

  return (
    <div className="rounded-lg border bg-card p-3">
      {err && (
        <div className="mb-2 rounded border border-destructive/30 bg-destructive/5 px-2 py-1 text-[10.5px] text-destructive">
          读取失败：{err}
          <button onClick={() => { setErr(""); void load(); }} className="ml-2 underline">
            重试
          </button>
        </div>
      )}
      <div className="mb-2 flex items-center gap-2 text-[12px] font-semibold">
        <Coins size={12} className="text-brand" /> 成本（近 {data.days} 天）
        {data.priced_ratio < 1 && (
          <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-normal text-amber-600">
            仅 {(data.priced_ratio * 100).toFixed(0)}% 调用配了价
          </span>
        )}
        {msg && <span className="ml-auto text-[10.5px] font-normal text-emerald-600">{msg}</span>}
      </div>

      {unpriced.length > 0 && (
        <div className="mb-2 rounded border border-amber-500/40 bg-amber-500/10 px-2 py-1.5 text-[10.5px] leading-relaxed text-amber-700">
          还有 <b>{unpriced.length}</b> 个模型没配价（{unpriced.slice(0, 3).join("、")}
          {unpriced.length > 3 ? " 等" : ""}）——这些调用按 <b>0 元</b>记账，总成本会被低估。
          <button onClick={() => setHelp(!help)} className="ml-1 underline">
            {help ? "收起" : "怎么填？"}
          </button>
        </div>
      )}

      {help && (
        <div className="mb-2 rounded border bg-secondary/40 p-2 text-[10.5px] leading-relaxed">
          <div className="mb-1 font-medium">三个字段怎么填</div>
          <table className="w-full">
            <tbody>
              <tr>
                <td className="w-20 align-top font-mono">输入价</td>
                <td>
                  填「<b>缓存未命中</b>」那一档，单位元/百万 token。
                  官方有命中/未命中两档时，填<b>未命中</b>=不会低估。
                </td>
              </tr>
              <tr>
                <td className="align-top font-mono">输出价</td>
                <td>照官网输出价填，单位同上。</td>
              </tr>
              <tr>
                <td className="align-top font-mono">来源</td>
                <td>写官网链接或合同号，例如「官网 2026-10-30 高峰价」「合同 SC-2026-118」。</td>
              </tr>
            </tbody>
          </table>
          <div className="mt-1.5 rounded bg-background/60 px-2 py-1">
            <b>官方有峰谷两档时，填高峰价 = 成本上限</b>（宁可高估，不能低估）。
            本账本只有输入/输出两列，缓存命中部分无法单独计价，所以看板显示的是「上限」。
          </div>
          <div className="mt-1 text-muted-foreground">
            例：DeepSeek Flash 高峰价 → 输入 <span className="font-mono">2</span>、输出{" "}
            <span className="font-mono">8</span>；Pro 档 → <span className="font-mono">9</span> /{" "}
            <span className="font-mono">27</span>。
          </div>
        </div>
      )}

      <div className="grid grid-cols-4 gap-2 text-[11px]">
        <Kpi label="总成本" value={`¥${data.total_cost.toFixed(2)}`} />
        <Kpi
          label="每次成功任务"
          value={data.successful_runs ? `¥${data.cost_per_successful_run.toFixed(3)}` : "—"}
          hint={`${data.successful_runs} 个任务`}
        />
        <Kpi label="每条回复" value={`¥${data.cost_per_message.toFixed(4)}`} hint={`${data.assistant_messages} 条`} />
        <Kpi
          label="未配价调用"
          value={`${data.unpriced_calls}`}
          hint={`共 ${data.total_calls} 次`}
          warn={data.unpriced_calls > 0}
        />
      </div>

      <div className="mt-2 rounded border">
        <div className="flex items-center gap-2 border-b bg-secondary/40 px-2 py-1 text-[10.5px] text-muted-foreground">
          <span>模型单价（元/百万 token）</span>
          <span className="ml-auto">改价只影响之后的账单，历史不动</span>
        </div>
        <table className="w-full text-[11px]">
          <tbody>
            {allModels.map((mid) => {
              const p = priceMap.get(mid);
              const isEditing = editing === mid;
              return (
                <tr key={mid} className="border-t">
                  <td className="px-2 py-1">
                    {p?.display_name || mid}
                    <span className="ml-1 font-mono text-[10px] text-muted-foreground">{mid}</span>
                  </td>
                  <td className="px-2 py-1 text-right whitespace-nowrap">
                    {isEditing ? (
                      <EditRow
                        initIn={String(p?.input_per_mtok ?? 0)}
                        initOut={String(p?.output_per_mtok ?? 0)}
                        onCancel={() => setEditing("")}
                        onSave={(i, o, n) => void save(mid, i, o, n)}
                      />
                    ) : p ? (
                      <>
                        <span className="font-mono">
                          {p.input_per_mtok} / {p.output_per_mtok}
                        </span>
                        <span className="ml-2 text-[10px] text-muted-foreground">入 / 出</span>
                      </>
                    ) : (
                      <span className="text-amber-600">未配价（记 0）</span>
                    )}
                  </td>
                  <td className="px-2 py-1 text-right whitespace-nowrap">
                    {!isEditing && (
                      <button
                        onClick={() => setEditing(mid)}
                        className="flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] text-muted-foreground hover:border-brand hover:text-brand"
                        title="设置单价"
                      >
                        <Pencil size={10} /> {p ? "改价" : "配价"}
                      </button>
                    )}
                  </td>
                </tr>
              );
            })}
            {allModels.length === 0 && (
              <tr>
                <td className="px-2 py-3 text-center text-[10.5px] text-muted-foreground">
                  还没有模型调用记录
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      <div className="mt-1.5 text-[10px] leading-relaxed text-muted-foreground">
        怎么填：① 输入价填<b>缓存未命中</b>那一档（官方有命中/未命中两档，填未命中=不会低估）；
        ② 输出价照抄；③ 来源写官网链接或合同号。官方若有峰谷两档，填<b>高峰价</b>=成本上限。
        单位统一是「元 / 百万 token」。
      </div>

      {data.by_entry.length > 0 && (
        <div className="mt-2 grid grid-cols-2 gap-2 text-[10.5px]">
          <div className="rounded border p-1.5">
            <div className="mb-1 text-muted-foreground">按入口</div>
            {data.by_entry.map((e) => (
              <div key={e.entry} className="flex justify-between">
                <span className="truncate">{e.entry || "(未知)"}</span>
                <span className="font-mono">¥{e.cost.toFixed(3)}</span>
              </div>
            ))}
          </div>
          <div className="rounded border p-1.5">
            <div className="mb-1 text-muted-foreground">按模型</div>
            {data.by_model.map((m) => (
              <div key={m.model} className="flex justify-between">
                <span className="truncate">{m.model}</span>
                <span className="font-mono">¥{m.cost.toFixed(3)}</span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

function Kpi({ label, value, hint, warn }: { label: string; value: string; hint?: string; warn?: boolean }) {
  return (
    <div className="rounded border p-1.5">
      <div className="text-[10px] text-muted-foreground">{label}</div>
      <div className={`font-mono text-[13px] ${warn ? "text-amber-600" : ""}`}>{value}</div>
      {hint && <div className="text-[9.5px] text-muted-foreground">{hint}</div>}
    </div>
  );
}

function EditRow({
  initIn,
  initOut,
  onSave,
  onCancel,
}: {
  initIn: string;
  initOut: string;
  onSave: (i: string, o: string, note: string) => void;
  onCancel: () => void;
}) {
  const [i, setI] = useState(initIn);
  const [o, setO] = useState(initOut);
  const [n, setN] = useState("");
  return (
    <span className="flex items-center justify-end gap-1">
      <input
        value={i}
        onChange={(e) => setI(e.target.value)}
        placeholder="输入价"
        title="输入单价：填「缓存未命中」那一档（元/百万 token）"
        className="w-16 rounded border bg-background px-1 py-0.5 text-right font-mono"
      />
      <input
        value={o}
        onChange={(e) => setO(e.target.value)}
        placeholder="输出价"
        title="输出单价：元/百万 token"
        className="w-16 rounded border bg-background px-1 py-0.5 text-right font-mono"
      />
      <span className="text-[10px] text-muted-foreground">元/M</span>
      <input
        value={n}
        onChange={(e) => setN(e.target.value)}
        placeholder="来源(官网/合同号)"
        className="w-28 rounded border bg-background px-1 py-0.5"
      />
      <button onClick={() => onSave(i, o, n)} className="rounded bg-primary px-1.5 py-0.5 text-[10px] text-primary-foreground">
        存
      </button>
      <button onClick={onCancel} className="text-[10px] text-muted-foreground">
        取消
      </button>
    </span>
  );
}
