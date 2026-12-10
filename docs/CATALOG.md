# 能力目录（/v1/catalog）：让别人知道"有什么能调"

> 没有目录，每个接入方都要来问一遍"你们有哪些模型/工具/知识库"，问完还不一定对。
> 目录化之后，"有什么"是接口返回的事实，不是人的记忆。

## 1. 为什么要它（TD-073）

```
平台侧  →  "我们有 5 个模型、4 个工具、4 个知识库"        （靠人记，容易变，容易错）
接入方  →  "我该调哪个接口、参数怎么传、以后会不会变"      （只能来问，问完写死在文档里）
```

目录把这三件事变成机器可读：
① 有什么（sections）；② 什么版本（catalog_version）；③ 变没变（etag）。

## 2. 接口

```
GET /v1/catalog            完整目录（含 sections / changelog / versioning）
GET /v1/catalog/version    轻量版：只回版本 + 各类数量 + etag
```

两者都支持 `If-None-Match: <etag>` → 命中返回 **304**（无响应体）。
轮询成本必须足够低，否则没人会轮询——这是"变更通知"能不能落地的关键。

## 3. 目录结构

```json
{
  "catalog_version": "1.0.0",
  "etag": "W/23d644ad...",
  "platform": { "name": "企业 AI 平台", "api_base": "/v1", "auth": "Bearer <虚拟 Key>" },
  "sections": {
    "models":    [{"id": "deepseek-chat", "label": "DeepSeek V3", "vendor": "deepseek"}],
    "tools":     [{"server": "ifsreal", "name": "IFS 采购系统", "category": "采购"}],
    "knowledge": [{"id": "kb_...", "name": "平台使用手册", "mode": "fulltext", "chunks": 285}],
    "workflows": [{"id": "...", "name": "退货审批", "enabled": true}],
    "agents":    [{"id": "purchase_analyst", "name": "采购单分析", "published_version": 5}],
    "endpoints": [{"method": "POST", "path": "/v1/chat/completions", "purpose": "..."}]
  },
  "changelog": [{"version": "1.0.0", "date": "2026-11-03", "note": "首个版本"}],
  "versioning": "新增能力 → minor；删除或改签名 → major"
}
```

## 4. 版本规则（对外承诺）

| 变更 | 版本动作 |
|---|---|
| 新增模型/工具/知识库/工作流 | `1.0.0 → 1.1.0`（minor） |
| 新增字段 | minor |
| 删除能力、改字段名、改语义 | `1.x → 2.0.0`（major） |
| 仅内容更新（文档数量变） | 不动版本，etag 会变 |

**etag 只反映 sections 的内容**，所以"加了一个模型"会同时改版本号与 etag，
"改了个名字的文档"只改 etag——接入方可以据此决定要不要重新拉全量。

## 5. 只描述"能调什么"，不描述"怎么实现"

目录里不放内部表名、不放代码路径、不放密钥提示。
原因：目录一旦对外，它就成了承诺；内部结构不该被写成对外契约。

## 6. 已知限制

```
① 目录不校验权限：任何登录用户都能看到"有哪些能力"，
   但能不能调仍由工具/模型级 RBAC 决定（目录是地图，不是钥匙）
② 工具条目来自 MCP 服务清单，不展开到单个工具名（工具列表仍走 tools/list）
③ 没有推送：只有 etag 轮询。要做"变更通知"下一步是 webhook（未立项）
```
