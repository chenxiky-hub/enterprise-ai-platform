import type { RestToolDefinition } from "../../api/types";

const input = "w-full rounded-md border bg-background px-2 py-1.5 text-xs";

export function RestToolFields({
  value, onChange,
}: { value: RestToolDefinition; onChange: (value: RestToolDefinition) => void }) {
  const updateParameter = (index: number, update: Partial<RestToolDefinition["parameters"][number]>) =>
    onChange({ ...value, parameters: value.parameters.map((parameter, i) => i === index ? { ...parameter, ...update } : parameter) });
  return (
    <fieldset className="space-y-3 rounded-md border p-3">
      <legend className="px-1 text-xs font-medium">只读工具 · GET</legend>
      <div className="grid gap-2 sm:grid-cols-2">
        <label className="space-y-1 text-xs">
          <span>工具名</span>
          <input className={input} value={value.name} placeholder="oms.order_status"
            onChange={(e) => onChange({ ...value, name: e.target.value })} />
        </label>
        <label className="space-y-1 text-xs">
          <span>工具说明</span>
          <input className={input} value={value.description} placeholder="按订单号查询履约状态"
            onChange={(e) => onChange({ ...value, description: e.target.value })} />
        </label>
        <label className="space-y-1 text-xs">
          <span>JSON 返回路径</span>
          <input className={input} value={value.response_path} placeholder="如 data.status，留空返回完整 JSON"
            onChange={(e) => onChange({ ...value, response_path: e.target.value })} />
        </label>
        <label className="space-y-1 text-xs">
          <span>同源健康检查路径</span>
          <input className={input} value={value.health_path} placeholder="如 /health，可留空"
            onChange={(e) => onChange({ ...value, health_path: e.target.value })} />
        </label>
      </div>
      {value.parameters.map((parameter, index) => (
        <div key={index} className="grid grid-cols-2 items-end gap-2 rounded-md border p-2 sm:grid-cols-4">
          <label className="space-y-1 text-xs"><span>工具参数</span>
            <input className={input} value={parameter.name} placeholder="order_no"
              onChange={(e) => updateParameter(index, { name: e.target.value })} />
          </label>
          <label className="space-y-1 text-xs"><span>上游查询参数</span>
            <input className={input} value={parameter.query_name} placeholder="留空则同名"
              onChange={(e) => updateParameter(index, { query_name: e.target.value })} />
          </label>
          <label className="space-y-1 text-xs"><span>类型</span>
            <select className={input} value={parameter.type}
              onChange={(e) => updateParameter(index, { type: e.target.value as typeof parameter.type })}>
              <option value="string">字符串</option>
              <option value="integer">整数</option>
              <option value="number">数字</option>
              <option value="boolean">布尔值</option>
            </select>
          </label>
          <label className="flex items-center gap-1 py-1 text-xs">
            <input type="checkbox" checked={parameter.required}
              onChange={(e) => updateParameter(index, { required: e.target.checked })} /> 必填
          </label>
          <label className="space-y-1 text-xs sm:col-span-3"><span>参数说明</span>
            <input className={input} value={parameter.description}
              onChange={(e) => updateParameter(index, { description: e.target.value })} />
          </label>
          <button type="button" className="rounded-md border px-2 py-1 text-xs"
            onClick={() => onChange({ ...value, parameters: value.parameters.filter((_, i) => i !== index) })}>
            移除参数
          </button>
        </div>
      ))}
      <button type="button" className="rounded-md border px-2 py-1 text-xs" disabled={value.parameters.length >= 16}
        onClick={() => onChange({
          ...value,
          parameters: [...value.parameters, { name: "", query_name: "", type: "string", description: "", required: false }],
        })}>
        添加查询参数
      </button>
    </fieldset>
  );
}
