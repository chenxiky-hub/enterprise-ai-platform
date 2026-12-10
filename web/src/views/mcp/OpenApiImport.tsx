import { useState } from "react";
import type { RestToolDefinition } from "../../api/types";
import { importedToolName, importEndpoint, MAX_OPENAPI_BYTES, parseOpenApi } from "./parseOpenApi";
import type { OpenApiOperation } from "./parseOpenApi";

const input = "w-full rounded-md border bg-background px-2 py-1.5 text-xs";

export function OpenApiImport({
  systemName, onImport, onClose,
}: {
  systemName: string;
  onImport: (endpoint: string, tool: RestToolDefinition) => void;
  onClose: () => void;
}) {
  const [source, setSource] = useState("");
  const [operations, setOperations] = useState<OpenApiOperation[]>([]);
  const [path, setPath] = useState("");
  const [base, setBase] = useState("");
  const [responsePath, setResponsePath] = useState("");
  const [error, setError] = useState("");
  const [reading, setReading] = useState(false);
  const selected = operations.find((operation) => operation.path === path);

  function select(operation?: OpenApiOperation) {
    setPath(operation?.path ?? "");
    const server = operation?.server ?? "";
    setBase(/^https?:\/\//i.test(server) ? server : "");
    setResponsePath("");
  }

  function parse(value: string) {
    setSource(value);
    setError("");
    try {
      const parsed = parseOpenApi(value);
      setOperations(parsed);
      select(parsed.find((operation) => !operation.unavailable));
    } catch (err) {
      setOperations([]);
      select();
      setError((err as Error).message);
    }
  }

  return (
    <fieldset className="space-y-3 rounded-md border p-3">
      <legend className="px-1 text-xs font-semibold">从 OpenAPI JSON 导入</legend>
      <label className="block space-y-1 text-xs">
        <span>上传 OpenAPI 或 Swagger JSON</span>
        <input
          type="file"
          accept=".json,application/json"
          className={input}
          disabled={reading}
          onChange={async (event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            if (!file) return;
            if (file.size > MAX_OPENAPI_BYTES) {
              setError("JSON 文件不能超过 2 MiB");
              return;
            }
            setReading(true);
            try {
              parse(await file.text());
            } catch {
              setError("无法读取 JSON 文件");
            } finally {
              setReading(false);
            }
          }}
        />
      </label>
      <label className="block space-y-1 text-xs">
        <span>或粘贴 JSON</span>
        <textarea
          className={input}
          rows={4}
          value={source}
          onChange={(event) => {
            setSource(event.target.value);
            setOperations([]);
            setError("");
            select();
          }}
          disabled={reading}
          spellCheck={false}
        />
      </label>
      <button type="button" className="rounded-md border px-2 py-1 text-xs" disabled={!source.trim() || reading}
        onClick={() => parse(source)}>解析接口</button>
      {operations.length > 0 && (
        <div className="space-y-2">
          <label className="block space-y-1 text-xs">
            <span>GET 接口</span>
            <select className={input} value={path}
              onChange={(event) => select(operations.find((operation) => operation.path === event.target.value))}>
              <option value="">选择接口</option>
              {operations.map((operation) => (
                <option key={operation.path} value={operation.path} disabled={Boolean(operation.unavailable)}>
                  {operation.path} · {operation.unavailable ?? operation.label}
                </option>
              ))}
            </select>
          </label>
          {selected && (
            <>
              <label className="block space-y-1 text-xs">
                <span>服务地址（含公共路径前缀）</span>
                <input className={input} value={base} placeholder="https://oms.example.com/v1"
                  onChange={(event) => setBase(event.target.value)} />
                {selected.server && !/^https?:\/\//i.test(selected.server) && (
                  <span className="block text-muted-foreground">文档中的相对服务地址为 {selected.server}</span>
                )}
              </label>
              {selected.responsePaths.length > 0 && (
                <label className="block space-y-1 text-xs">
                  <span>提取返回字段</span>
                  <select className={input} value={responsePath} onChange={(event) => setResponsePath(event.target.value)}>
                    <option value="">返回完整 JSON</option>
                    {selected.responsePaths.map((field) => <option key={field}>{field}</option>)}
                  </select>
                </label>
              )}
              <p className="text-xs text-muted-foreground">
                将填入 {selected.parameters.length} 个查询参数。导入后请核对参数和下游鉴权。
              </p>
            </>
          )}
        </div>
      )}
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
      <div className="flex gap-2 text-xs">
        <button type="button" className="rounded-md border px-2 py-1" onClick={onClose}>关闭导入</button>
        <button type="button" className="rounded-md bg-primary px-2 py-1 text-primary-foreground disabled:opacity-40"
          disabled={!selected || !base.trim() || reading}
          onClick={() => {
            if (!selected) return;
            try {
              onImport(importEndpoint(base, selected.path), {
                name: importedToolName(systemName, selected),
                description: selected.description,
                parameters: selected.parameters,
                response_path: responsePath,
                health_path: "",
              });
            } catch (err) {
              setError((err as Error).message);
            }
          }}>
          填入连接配置
        </button>
      </div>
    </fieldset>
  );
}
