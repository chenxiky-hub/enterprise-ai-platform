# MCP 服务对接清单（给业务系统团队）

完成业务登记、平台配置或应用 API 联调时，先看 [架构说明](ARCHITECTURE.md) 与 [能力目录](CATALOG.md)。

本平台通过 **MCP 网关**调用各业务系统的 MCP 服务。本文列出平台侧的硬性要求，
业务方按此实现即可被平台"发布 → 调用 → 广场展示 → 模型自动使用"，**无需改动本平台代码**。

> **想要现成的样例？** 直接看第 6 节 —— IFS 的 Java 实现已在生产跑通，
> 源码在 [`examples/ifs-mcp-controller.java`](./examples/ifs-mcp-controller.java)，
> 照抄结构、只换 `tools/list` 与 `tools/call` 的业务逻辑即可。

---

## 在 MCP 广场配置业务系统和连接
1. 管理员先创建业务系统，填写名称、环境和负责人。同一个业务系统可以包含多条 MCP 连接。
2. 添加连接，选择所属系统，填写完整 MCP 端点及凭据，点击「保存并测试连接」。
3. 在发现的工具中勾选要发布的工具，点击「保存工具发布范围」。新建连接在选择工具前不会暴露工具，已有连接可以继续沿用自动发布。
4. 广场按业务系统汇总在线连接。页面可见时每 30 秒刷新，手动测试会立即探测。探针只检查初始化与工具发现，实际业务调用可通过工具试用单独验证。

现有 `base_url` 配置仍使用 `{base_url}/mcp`。新表单使用完整端点 URL，协议仍遵循下方约定。

## 1. 协议要求（必须）

| 项 | 要求 |
|---|---|
| 端点 | `POST` 到界面配置的完整 MCP 端点 |
| 协议 | JSON-RPC 2.0，`Content-Type: application/json` |
| 方法 | `initialize`（健康探测）、`tools/list`（工具发现）、`tools/call`（执行） |
| 传输 | HTTP（SSE / stdio 暂未支持） |
| 超时 | 平台默认 15s，工具执行 20s；超时按上游不可用处理 |

### 1.1 initialize

```json
// 请求
{"jsonrpc":"2.0","id":"p1","method":"initialize","params":{}}
// 响应：版本号会展示在广场卡片上
{"jsonrpc":"2.0","id":"p1","result":{"protocolVersion":"2025-06-18",
  "serverInfo":{"name":"ifs","version":"1.2.0"}}}
```

### 1.2 tools/list

```json
{"jsonrpc":"2.0","id":"t1","method":"tools/list"}
{"jsonrpc":"2.0","id":"t1","result":{"tools":[{
  "name": "ifs.order_status",
  "description": "查询采购订单/备货需求状态（只读）",
  "inputSchema": {
    "type": "object",
    "properties": {"order_no": {"type": "string", "minLength": 4, "maxLength": 32}},
    "required": ["order_no"],
    "additionalProperties": false
  },
  "annotations": {"readOnlyHint": true, "title": "订单状态查询"}
}]}}
```

### 1.3 tools/call

```json
// 请求
{"jsonrpc":"2.0","id":"c1","method":"tools/call",
 "params":{"name":"ifs.order_status","arguments":{"order_no":"PO202403210003"}}}
// 响应：content[].text 里放 JSON 字符串
{"jsonrpc":"2.0","id":"c1","result":{"content":[{"type":"text",
  "text":"{\"ok\":true,\"data\":{\"status\":\"已审批\"}}"}]}}
```

---

## 2. ⚠️ 三个最容易踩的坑

### 2.1 风险标注缺失 = 被当写操作拦下

平台的规则是 **fail-closed**：只有 `annotations.readOnlyHint === true` 才当只读工具允许执行；
**没声明或声明为 false，一律按写操作处理**。启用写审批时，未获批的调用返回 `409` 和审批单编号。

> 只读查询一定要加 `"annotations": {"readOnlyHint": true}`。
> 这是故意的：宁可拦住一个只读工具，也不能放过一个写工具。

### 2.2 工具名要登记权限码

平台按 `tool:<工具名>:call` 做 RBAC，例如 `tool:ifs.order_status:call`。
新工具上线时需平台管理员创建对应权限码并授予角色，否则普通用户调用返回 **403**
（超级管理员和本地开发态不受限）。

### 2.3 鉴权方式必须匹配

平台支持四种出站鉴权（在「添加 MCP 连接」里选）：

| 模式 | 平台发出的头 | 适用 |
|---|---|---|
| `passthrough` | 透传平台用户令牌 | 平台自建适配器（需要按用户做工具级鉴权） |
| `bearer` | `Authorization: Bearer <凭据>` | 静态 appKey / token |
| `header` | `<自定义头名>: <凭据>` | `X-Api-Key` 之类 |
| `none` | 不带头 | 内网无鉴权 |

平台在有对应值时会附加调用人和范围请求头，供下游执行数据权限过滤：

```
X-EAP-User-Id:    u_planner          # 调用人
X-EAP-Data-Scope: warehouse=NB;org=SC # 平台侧数据范围（可能为空）
```

> **动态签名不在上表内**。若业务方要求"每次请求现算签名"
> （如某些系统的 `MD5(secret+body+secret) → Base64 → 大写`），
> 需要平台新增 `signature` 鉴权类型并实现对应签名器 —— 找平台侧开发确认。

---

## 3. 数据权限由谁负责

平台不假设下游有数据权限，也不替下游过滤。两种做法：

下游先认证可信调用方，再按业务规则限制返回值。平台的工具级 RBAC 控制哪些角色能调用工具，行级或仓库级过滤由业务系统执行。

---

## 4. 联调步骤（业务方视角）

1. 服务部署好，从平台机器上向完整 MCP 端点发出一条 POST，确认可达
2. 自测四条：
   ```bash
   curl -s -X POST $BASE/mcp -H 'Content-Type: application/json' \
     -d '{"jsonrpc":"2.0","id":"1","method":"initialize","params":{}}'
   curl -s -X POST $BASE/mcp -H 'Content-Type: application/json' \
     -d '{"jsonrpc":"2.0","id":"2","method":"tools/list"}'
   curl -s -X POST $BASE/mcp -H 'Content-Type: application/json' \
     -H 'Authorization: Bearer <你的 key>' \
     -d '{"jsonrpc":"2.0","id":"3","method":"tools/call","params":{"name":"<工具名>","arguments":{...}}}'
   ```
3. 告诉平台侧：地址、鉴权方式与凭据、工具清单（或让平台用 `/test` 自动发现）
4. 平台「添加 MCP 连接」→「保存并测试连接」→ 查看在线状态、版本和发现的工具数
5. 平台管理员建权限码 → 授予角色 → 广场可见可试用 → 模型可自动调用

---

## 5. 常见错误对照

| 现象 | 多半原因 |
|---|---|
| 测试连接 `offline` | 完整端点不可达、鉴权失败或响应不符合平台 MCP 约定 |
| `offline` 但 curl 通 | 鉴权头不对（`auth_type` 选错或凭据错） |
| 工具数 = 0 但服务在线 | 上游返回空清单，或平台尚未发布任何工具 |
| 调用 409「写操作需审批」 | 该工具按写操作治理。按审批单处理，并核对只读工具的标记 |
| 调用 403 | 没有 `tool:<name>:call` 权限 |
| 调用 422 | `arguments` 不满足 `inputSchema`（多字段/缺必填/类型错） |
| 调用 502 | 上游 5xx 或超时 |

---

## 6. 附：Java 侧参考实现（IFS 实际接入代码）

完整代码见 `src/eap/servers/ifs/` 下的适配器实现。
（Spring Boot，挂在既有 RuoYi/若依 体系内，179 行核心逻辑）

这是**已经在生产环境跑通**的实现，平台侧已用它取到真实订单状态。其它业务系统可直接照抄结构。

### 6.1 骨架

```java
@RestController
@RequestMapping("/api")          // ← 关键：落在 /api/mcp，走免签名白名单
public class McpRpcController extends McpBaseController {

    @PostMapping("/mcp")
    public Map<String, Object> handle(
            @RequestHeader(value = "Authorization", required = false) String authHeader,
            @RequestBody Map<String, Object> rpcRequest) {
        String method = Convert.toStr(rpcRequest.get("method"));
        Object id = rpcRequest.get("id");
        switch (method == null ? "" : method) {
            case "initialize":  return successResult(id, buildInitializeResult());
            case "tools/list":  return successResult(id, buildToolsListResult());
            case "tools/call":  return handleToolsCall(authHeader, id, rpcRequest.get("params"));
            default:            return errorResult(id, -32601, "不支持的方法：" + method);
        }
    }
}
```

### 6.2 五个必须照做的点

| # | 要点 | 不这么做会怎样 |
|---|---|---|
| 1 | 类上 `@RequestMapping("/api")`，方法 `@PostMapping("/mcp")` → 实际路径 `/api/mcp` | 走不到免签名白名单，被 SSO 302 到登录页 |
| 2 | `initialize` / `tools/list` **不鉴权**，只有 `tools/call` 校验 `Bearer` | 连接在线只代表工具可发现，调用凭据由工具试用验证 |
| 3 | 只读工具必须 `annotations.readOnlyHint = true` | 平台 fail-closed，一律 409 拒绝 |
| 4 | `inputSchema.additionalProperties = false` + 明确 `minLength/maxItems` | 模型臆造字段也能通过，脏参数打到业务层 |
| 5 | 把鉴权错误也统一转成 `-32602` | 工具试用时无法区分鉴权失败与参数错误 |

### 6.3 两个容易忽略的细节

**① 参数是数组，不是单值**

```java
private List<String> extractOrderNos(Map<?, ?> arguments) {
    Object raw = arguments == null ? null : arguments.get("order_nos");  // 注意是复数
    if (!(raw instanceof List) || CollectionUtils.isEmpty((List<?>) raw)) {
        throw new IllegalArgumentException("order_nos 不能为空，必须为订单号数组");
    }
    // 数量上限 + 长度校验 + 去重保序
}
```

平台按 schema 自动生成表单（数组用逗号分隔），所以 **schema 和实际解析必须严格一致**，
否则用户填对了也会 422。

**② 结果必须放进 `content[].text`，且是 JSON 字符串**

```java
private Map<String, Object> buildToolContent(Map<String, Object> data) {
    Map<String, Object> textContent = new LinkedHashMap<>(2);
    textContent.put("type", "text");
    textContent.put("text", objectMapper.writeValueAsString(data));  // 序列化成字符串
    return toMap("content", Arrays.asList(textContent));
}
```

返回体统一 `{ok: true, data: ...}`，平台会原样透给模型；不符合这个结构也能用，
但广场的"试用"面板展示会比较原始。

### 6.4 错误码约定

| 码 | 含义 | 平台行为 |
|---|---|---|
| `-32601` | 方法/工具不存在 | 报"上游不支持" |
| `-32602` | 参数校验失败 | 报参数错误；**也用于证明凭据已通过** |
| `-32603` | 内部错误 | 报上游 5xx |
| `-32001` | 鉴权失败（自定义区间） | 报"凭据被拒"并回显原因 |

> 注意：这些错误都以 **HTTP 200 + JSON-RPC error** 返回，不是 4xx。
> 如果服务只在 `tools/call` 校验凭据，请通过广场的工具试用验证实际调用权限。

### 6.5 部署检查

```bash
# 1) 路径必须通（返回 result，不能是 302）
curl -s -X POST http://<host>:8082/api/mcp -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":"1","method":"initialize","params":{}}'

# 2) 工具定义必须带 readOnlyHint
curl -s -X POST http://<host>:8082/api/mcp -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":"2","method":"tools/list"}'

# 3) 鉴权与参数
curl -s -X POST http://<host>:8082/api/mcp -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer <appKey>' \
  -d '{"jsonrpc":"2.0","id":"3","method":"tools/call","params":{
        "name":"ifs.order_status","arguments":{"order_nos":["PO202403210003"]}}}'
```

平台侧「添加 MCP 连接」填写：

```
MCP 端点   http://<host>:8082/api/mcp
下游鉴权   bearer
凭据       <appKey>
```
