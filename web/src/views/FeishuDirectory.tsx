import { useEffect, useState } from "react";
import { api } from "../api/client";

export function FeishuDirectory({ token, canWrite }: { token: string; canWrite: boolean }) {
  const [directory, setDirectory] = useState<Awaited<ReturnType<typeof api.feishuDirectory>> | null>(null);
  const [offset, setOffset] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    setLoading(true);
    void api.feishuDirectory(token, offset).then((result) => {
      if (active) {
        setDirectory(result);
        setError("");
      }
    }).catch((err: Error) => {
      if (active) setError(err.message);
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, [token, offset, refresh]);

  async function sync() {
    setSyncing(true);
    setError("");
    setStatus("");
    try {
      const result = await api.feishuSync(token);
      setStatus(`已读取 ${result.departments} 个部门、${result.members} 位成员，新增 ${result.created} 个平台账号。`);
      setOffset(0);
      setRefresh((value) => value + 1);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSyncing(false);
    }
  }

  return (
    <section className="scroll-thin min-h-0 flex-1 overflow-auto p-4">
      <header className="mb-3 flex items-center justify-between gap-2">
        <h2 className="text-sm font-medium">飞书通讯录</h2>
        {canWrite ? (
          <button
            type="button"
            onClick={() => void sync()}
            disabled={syncing || loading || !directory?.configured}
            className="rounded-md border px-2.5 py-1.5 text-xs disabled:opacity-40"
          >
            {syncing ? "正在同步…" : "立即同步"}
          </button>
        ) : (
          <span className="text-[10.5px] text-muted-foreground" title="同步通讯录需要「组织架构：同步」权限">
            只读视图
          </span>
        )}
      </header>
      {status && <p role="status" className="mb-3 text-xs">{status}</p>}
      {error && <p role="alert" className="mb-3 text-xs text-destructive">{error}</p>}
      {directory && !directory.configured && <p className="mb-3 text-xs text-muted-foreground">飞书通讯录同步尚未配置。</p>}
      <div className="overflow-x-auto rounded-md border">
        <table className="w-full text-left text-xs">
          <thead className="bg-secondary">
            <tr><th className="p-2">姓名</th><th className="p-2">所属部门</th><th className="p-2">平台账号状态</th></tr>
          </thead>
          <tbody>
            {directory?.items.map((member) => (
              <tr className="border-t" key={member.id}>
                <td className="p-2">{member.display_name}</td>
                <td className="p-2">{member.department || "—"}</td>
                <td className="p-2">{member.status === "active" ? "启用" : "停用"}</td>
              </tr>
            ))}
            {!directory?.items.length && (
              <tr><td className="p-2 text-muted-foreground" colSpan={3}>{loading ? "正在加载…" : "暂无已导入成员"}</td></tr>
            )}
          </tbody>
        </table>
      </div>
      {directory && (
        <footer className="mt-3 flex items-center gap-2 text-xs">
          <span className="mr-auto text-muted-foreground">共 {directory.total} 位成员</span>
          <button type="button" disabled={loading || offset === 0} className="rounded border px-2 py-1 disabled:opacity-40"
            onClick={() => setOffset(Math.max(0, offset - directory.page_size))}>上一页</button>
          <button type="button" disabled={loading || offset + directory.page_size >= directory.total}
            className="rounded border px-2 py-1 disabled:opacity-40"
            onClick={() => setOffset(offset + directory.page_size)}>下一页</button>
        </footer>
      )}
    </section>
  );
}
