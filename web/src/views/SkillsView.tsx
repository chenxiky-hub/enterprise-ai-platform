import { useCallback, useEffect, useMemo, useState } from "react";
import { Search, Folder, Sparkles, X, ArrowRight, Wrench } from "lucide-react";
import { api } from "../api/client";
import type { SkillInfo } from "../api/types";
import { cn } from "../lib/cn";

const VARS = /\{\{\s*([^}]+?)\s*\}\}/g;

function extractVars(prompt: string): string[] {
  const out: string[] = [];
  for (const m of prompt.matchAll(VARS)) if (!out.includes(m[1])) out.push(m[1]);
  return out;
}

function fill(prompt: string, values: Record<string, string>): string {
  return prompt.replace(VARS, (_, k: string) => values[k]?.trim() || `{{${k}}}`);
}

export function SkillsView({ token, onUse }: { token: string; onUse: (prompt: string) => void }) {
  const [skills, setSkills] = useState<SkillInfo[]>([]);
  const [categories, setCategories] = useState<string[]>([]);
  const [q, setQ] = useState("");
  const [cat, setCat] = useState("全部");
  const [loading, setLoading] = useState(true);
  const [active, setActive] = useState<SkillInfo | null>(null);
  const [values, setValues] = useState<Record<string, string>>({});

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const d = await api.listSkills(token);
      setSkills(d.items);
      setCategories(d.categories);
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => {
    void load();
  }, [load]);

  const filtered = useMemo(() => {
    const kw = q.trim().toLowerCase();
    return skills.filter((s) => {
      if (cat !== "全部" && s.category !== cat) return false;
      if (!kw) return true;
      return (
        s.name.toLowerCase().includes(kw) ||
        s.description.toLowerCase().includes(kw) ||
        s.category.toLowerCase().includes(kw)
      );
    });
  }, [skills, q, cat]);

  function open(s: SkillInfo) {
    setActive(s);
    setValues({});
  }

  const vars = active ? extractVars(active.prompt) : [];

  return (
    <div className="flex min-h-0 flex-1 gap-4 overflow-hidden p-4">
      <aside className="hidden w-48 shrink-0 flex-col rounded-xl border bg-card p-2 md:flex">
        <div className="px-2 py-1.5 text-[11px] font-medium text-muted-foreground">Categories</div>
        <div className="mt-0.5 space-y-0.5">
          {["全部", ...categories].map((c) => (
            <button
              key={c}
              onClick={() => setCat(c)}
              className={cn(
                "flex w-full items-center gap-1.5 rounded-md px-2 py-1.5 text-left text-[12px]",
                cat === c ? "bg-brand/10 font-medium text-brand" : "text-muted-foreground hover:bg-secondary",
              )}
            >
              <Folder size={12} />
              <span className="truncate">{c}</span>
            </button>
          ))}
        </div>
      </aside>

      <section className="flex min-w-0 flex-1 flex-col rounded-xl border bg-card">
        <div className="flex items-center gap-2 border-b px-3 py-2.5">
          <div className="relative flex-1">
            <Search size={13} className="absolute left-2.5 top-2 text-muted-foreground" />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="搜索技能，如 订单 / 库存"
              className="w-full rounded-md border bg-background py-1.5 pl-7 pr-2 text-[12px] outline-none focus:ring-2 focus:ring-brand/20"
            />
          </div>
        </div>

        <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-3">
          {loading && <div className="py-12 text-center text-[12px] text-muted-foreground">加载中…</div>}
          {!loading && filtered.length === 0 && (
            <div className="rounded-lg border border-dashed px-3 py-12 text-center text-[12px] text-muted-foreground">
              还没有匹配的技能。
            </div>
          )}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {filtered.map((s) => (
              <button
                key={s.id}
                onClick={() => open(s)}
                className="flex h-full flex-col rounded-xl border bg-card p-3.5 text-left transition hover:border-brand/40 hover:shadow-sm"
              >
                <div className="flex items-start gap-2.5">
                  <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-brand/10 text-brand">
                    <Sparkles size={16} />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-[13px] font-semibold">{s.name}</div>
                    <div className="mt-0.5 flex items-center gap-1 text-[10px] text-muted-foreground">
                      <span className="rounded bg-secondary px-1.5 py-0.5">{s.category}</span>
                      {s.tools.length > 0 && (
                        <span className="flex items-center gap-0.5">
                          <Wrench size={9} /> {s.tools.length}
                        </span>
                      )}
                    </div>
                  </div>
                  <ArrowRight size={14} className="mt-1 shrink-0 text-muted-foreground" />
                </div>
                <p className="mt-2 line-clamp-3 min-h-[48px] text-[11.5px] leading-[1.45] text-muted-foreground">
                  {s.description}
                </p>
              </button>
            ))}
          </div>
        </div>

        <div className="border-t px-3 py-2 text-[10.5px] text-muted-foreground">
          技能 = 提示词 + 建议工具的任务模板，点开后填入参数即可带进对话。
        </div>
      </section>

      {active && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4"
          onClick={() => setActive(null)}
        >
          <div
            className="flex max-h-[82vh] w-full max-w-xl flex-col overflow-hidden rounded-xl border bg-card shadow-xl"
            onClick={(e) => e.stopPropagation()}
          >
            <header className="flex items-center gap-2 border-b px-5 py-3">
              <Sparkles size={14} className="text-brand" />
              <span className="text-[14px] font-semibold">{active.name}</span>
              <span className="rounded bg-secondary px-1.5 py-0.5 text-[10px]">{active.category}</span>
              <button onClick={() => setActive(null)} className="ml-auto text-muted-foreground">
                <X size={16} />
              </button>
            </header>

            <div className="scroll-thin min-h-0 flex-1 space-y-3 overflow-y-auto p-5">
              <p className="text-[11.5px] text-muted-foreground">{active.description}</p>

              <div>
                <div className="mb-1 text-[11px] font-medium text-muted-foreground">提示词模板</div>
                <pre className="scroll-thin whitespace-pre-wrap rounded-md border bg-secondary/30 p-2.5 font-mono text-[11px] leading-relaxed">
                  {active.prompt}
                </pre>
              </div>

              {vars.length > 0 && (
                <div className="space-y-2">
                  <div className="text-[11px] font-medium text-muted-foreground">填写参数</div>
                  {vars.map((v) => (
                    <label key={v} className="block">
                      <span className="mb-1 block text-[11px] text-muted-foreground">{v}</span>
                      <input
                        value={values[v] ?? ""}
                        onChange={(e) => setValues({ ...values, [v]: e.target.value })}
                        className="w-full rounded-md border bg-background px-2.5 py-1.5 text-[13px] outline-none focus:ring-2 focus:ring-brand/20"
                        placeholder={`请输入${v}`}
                      />
                    </label>
                  ))}
                </div>
              )}

              {active.tools.length > 0 && (
                <div>
                  <div className="mb-1 text-[11px] font-medium text-muted-foreground">建议工具</div>
                  <div className="flex flex-wrap gap-1">
                    {active.tools.map((t) => (
                      <span key={t} className="rounded border px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
                        {t}
                      </span>
                    ))}
                  </div>
                </div>
              )}
            </div>

            <footer className="flex items-center gap-2 border-t px-5 py-2.5">
              <button
                onClick={() => {
                  onUse(fill(active.prompt, values));
                  setActive(null);
                }}
                className="flex items-center gap-1 rounded-md bg-primary px-3 py-1.5 text-[12px] text-primary-foreground"
              >
                <ArrowRight size={12} /> 在对话中使用
              </button>
              <span className="text-[10px] text-muted-foreground">
                会切换到「对话」并带入提示词，由模型自行决定调用哪些工具
              </span>
            </footer>
          </div>
        </div>
      )}
    </div>
  );
}
