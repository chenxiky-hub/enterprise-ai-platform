import { useState } from "react";
import { api } from "../../api/client";
import type { McpSystem } from "../../api/types";

export function SystemForm({
  token,
  initial,
  onClose,
  onSaved,
}: {
  token: string;
  initial?: McpSystem;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [form, setForm] = useState<McpSystem>(
    initial ?? { name: "", display_name: "", environment: "", owner: "", enabled: true },
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const fields = [
    ["name", "系统标识"],
    ["display_name", "系统名称"],
    ["environment", "环境"],
    ["owner", "负责人"],
  ] as const;

  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-4">
      <form
        role="dialog"
        aria-modal="true"
        aria-label={initial ? "编辑业务系统" : "新建业务系统"}
        className="w-full max-w-md space-y-3 rounded-xl border bg-card p-5 shadow-xl"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setError("");
          try {
            await api.saveMcpSystem(token, { ...form, display_name: form.display_name.trim() }, !initial);
            onSaved();
            onClose();
          } catch (err) {
            setError((err as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        <h2 className="font-semibold">{initial ? "编辑业务系统" : "新建业务系统"}</h2>
        {fields.map(([key, label]) => (
          <label key={key} className="block text-sm">
            {label}
            <input
              className="mt-1 block w-full rounded-md border bg-background px-2 py-1.5"
              value={form[key]}
              onChange={(e) => setForm({ ...form, [key]: e.target.value })}
              disabled={key === "name" && Boolean(initial)}
              pattern={key === "name" ? "[a-z][a-z0-9_\\-]{1,63}" : undefined}
              required={key === "name" || key === "display_name"}
            />
          </label>
        ))}
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={form.enabled} onChange={(e) => setForm({ ...form, enabled: e.target.checked })} />
          启用系统及其已启用的 MCP 连接
        </label>
        {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
        <div className="flex justify-end gap-2 text-sm">
          <button type="button" className="rounded-md border px-3 py-1.5" onClick={onClose}>取消</button>
          <button disabled={busy} className="rounded-md bg-primary px-3 py-1.5 text-primary-foreground">保存</button>
        </div>
      </form>
    </div>
  );
}
