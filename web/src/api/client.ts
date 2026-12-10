import {
  ApiError,
  type AgentObservability,
  type ChatEvent,
  type LoginResult,
  type ApiKeyCreated,
  type ApiKeyInfo,
  type AvailableModels,
  type McpMarket,
  type SubscriptionRequest,
  type UsageOverview,
  type CostSummaryResp,
  type PriceItem,
  type TraceItem,
  type TraceDetail,
  type RuntimeConfigResp,
  type EmbeddingConfigResp,
  type VectorStoreResp,
  type KbBase,
  type KbDoc,
  type KbHit,
  type KbStatsResp,
  type ResilienceConfig,
  type MetricSummary,
  type AlertRuleItem,
  type AlertEventItem,
  type AlertEventList,
  type DifyAppItem,
  type SkillList,
  type ModelAdmin,
  type ModelCatalog,
  type Session,
  type VendorAdmin,
  type StoredMessage,
  type User,
  type AgentAdmin,
  type AgentVersionsResp,
  type DeptRoleMap,
  type QuotaRule,
  type QuotaAlert,
  type FeedbackStats,
  type KbQuality,
  type AppItem,
  type AppUsageRow,
  type FlowItem,
  type FlowRunResult,
  type CostBill,
  type DeptCost,
  type CatalogResp,
  type EvalCaseItem,
  type EvalRunItem,
} from "./types";

const TOKEN_KEY = "eap.token";

export const tokenStore = {
  get(): string | null {
    return sessionStorage.getItem(TOKEN_KEY);
  },
  set(token: string) {
    sessionStorage.setItem(TOKEN_KEY, token);
  },
  clear() {
    sessionStorage.removeItem(TOKEN_KEY);
  },
};

async function request<T>(path: string, init: RequestInit = {}, token?: string | null): Promise<T> {
  // FormData 上传时不能带 Content-Type（浏览器要自己补 boundary）
  const isForm = typeof FormData !== "undefined" && init.body instanceof FormData;
  const headers: Record<string, string> = {
    ...(isForm ? {} : { "Content-Type": "application/json" }),
    ...((init.headers as Record<string, string>) ?? {}),
  };
  if (token) headers["Authorization"] = `Bearer ${token}`;

  const res = await fetch(path, { ...init, headers });
  if (!res.ok) {
    // 后端统一错误体：{ error: { code, message, details }, request_id }
    const body = (await res.json().catch(() => null)) as
      | { error?: { code?: string; message?: string }; detail?: string }
      | null;
    const message = body?.error?.message ?? body?.detail ?? `请求失败 (${res.status})`;
    throw new ApiError(message, body?.error?.code ?? "HTTP_ERROR", res.status);
  }
  return (await res.json()) as T;
}

export const api = {
  // ---------- 审批与权限 ----------
  // ── 服务编排（DAG）
  toolList(token: string) {
    return request<{ count: number; items: { name: string; description: string; risk: string }[] }>(
      "/v1/tools",
      {},
      token,
    );
  },
  flows(token: string) {
    return request<{ items: FlowItem[] }>("/v1/flows", {}, token);
  },
  flowDetail(token: string, id: string) {
    return request<{ item: FlowItem; runs: { id: string; status: string; started_at: string; elapsed_ms: number }[] }>(
      `/v1/flows/${id}`,
      {},
      token,
    );
  },
  createFlow(token: string, body: { name: string; description?: string; spec: Record<string, unknown> }) {
    return request<{ ok: boolean; item: FlowItem }>("/v1/flows", { method: "POST", body: JSON.stringify(body) }, token);
  },
  updateFlow(token: string, id: string, body: Record<string, unknown>) {
    return request<{ ok: boolean; item: FlowItem }>(`/v1/flows/${id}`, { method: "PATCH", body: JSON.stringify(body) }, token);
  },
  publishFlow(token: string, id: string) {
    return request<{ ok: boolean; version: number; item: FlowItem }>(`/v1/flows/${id}/publish`, { method: "POST" }, token);
  },
  runFlow(token: string, id: string, input: Record<string, unknown>) {
    return request<FlowRunResult>(`/v1/flows/${id}/run`, { method: "POST", body: JSON.stringify({ input }) }, token);
  },

  // ── 应用维度（B 路线）
  rerunFlow(token: string, id: string, runId: string, input: Record<string, unknown> = {}) {
    return request<FlowRunResult>(
      `/v1/flows/${id}/runs/${runId}/rerun`,
      { method: "POST", body: JSON.stringify({ input }) },
      token,
    );
  },

  testFlowNode(token: string, id: string, nodeId: string, runId: string, input: Record<string, unknown> = {}) {
    return request<FlowRunResult>(
      `/v1/flows/${id}/nodes/${nodeId}/test`,
      { method: "POST", body: JSON.stringify({ run_id: runId, input }) },
      token,
    );
  },

  flowRuns(token: string, id: string, limit = 20) {
    return request<{
      items: {
        id: string;
        status: string;
        version: number;
        mode?: string;
        parent_run_id?: string;
        started_at: string;
        elapsed_ms: number;
        node_count: number;
        failed_count: number;
        error: string;
      }[];
    }>(`/v1/flows/${id}/runs?limit=${limit}`, {}, token);
  },

  flowRunDetail(token: string, runId: string) {
    return request<FlowRunResult>(`/v1/flow-runs/${runId}`, {}, token);
  },

  apps(token: string, q = "") {
    return request<{ items: AppItem[] }>(`/v1/apps${q ? `?q=${encodeURIComponent(q)}` : ""}`, {}, token);
  },
  createApp(token: string, body: { code: string; name: string; description?: string; department?: string }) {
    return request<{ ok: boolean; item: AppItem }>("/v1/apps", { method: "POST", body: JSON.stringify(body) }, token);
  },
  patchApp(token: string, id: string, body: Record<string, unknown>) {
    return request<{ ok: boolean; item: AppItem }>(
      `/v1/apps/${id}`,
      { method: "PATCH", body: JSON.stringify(body) },
      token,
    );
  },
  usageByApp(token: string, days = 30) {
    return request<{ days: number; items: AppUsageRow[]; total_cost: number }>(
      `/v1/admin/usage/by-app?days=${days}`,
      {},
      token,
    );
  },

  usageByDept(token: string, days = 30, basis: "app" | "user" = "app") {
    return request<DeptCost>(`/v1/admin/usage/by-department?days=${days}&basis=${basis}`, {}, token);
  },
  catalog(token: string) {
    return request<CatalogResp>("/v1/catalog", {}, token);
  },

  // ── 回答反馈与效果度量
  feedbackReasons() {
    return request<{ items: { key: string; label: string }[] }>("/v1/feedback/reasons");
  },
  submitFeedback(
    token: string,
    body: { message_id?: number; trace_id?: string; rating: 1 | -1; reason?: string; comment?: string },
  ) {
    return request<{ ok: boolean; action: string; message_id: number; rating: number }>(
      "/v1/feedback",
      { method: "POST", body: JSON.stringify(body) },
      token,
    );
  },
  myVotes(token: string, messageIds: number[]) {
    return request<{ items: { message_id: number; rating: number; reason: string }[] }>(
      `/v1/feedback/mine?message_ids=${messageIds.join(",")}`,
      {},
      token,
    );
  },
  feedbackStats(token: string, days = 30) {
    return request<FeedbackStats>(`/v1/admin/feedback/stats?days=${days}`, {}, token);
  },
  kbQuality(token: string, days = 30) {
    return request<KbQuality>(`/v1/admin/kb/quality?days=${days}`, {}, token);
  },

  approvals(token: string, scope: "pending" | "mine" | "all", kind = "") {
    const qs = `scope=${scope}${kind ? `&kind=${encodeURIComponent(kind)}` : ""}`;
    return request<{
      count: number;
      items: import("./types").ApprovalItem[];
      degraded?: boolean;
      scope_note?: string;
    }>(`/v1/approvals?${qs}`, {}, token);
  },
  approvalSummary(token: string) {
    return request<import("./types").ApprovalSummary>("/v1/approvals/summary", {}, token);
  },
  applyApproval(token: string, body: { kind: string; target: string; reason: string }) {
    return request<{ ok: boolean; id: string; duplicated: boolean }>("/v1/approvals", { method: "POST", body: JSON.stringify(body) }, token);
  },
  decideApproval(token: string, id: string, approve: boolean, note: string, expiresInDays?: number) {
    return request<{ ok: boolean; status: string; granted: string }>(
      `/v1/approvals/${id}/decide`,
      { method: "POST", body: JSON.stringify({ approve, note, expires_in_days: expiresInDays ?? null }) },
      token,
    );
  },
  myGrantedPerms(token: string) {
    return request<{ count: number; items: import("./types").GrantedPerm[] }>("/v1/approvals/user-permissions", {}, token);
  },

  createUser(token: string, body: Record<string, unknown>) {
    return request<{ ok: boolean; id: string; initial_password?: string; hint?: string }>(
      "/v1/admin/users", { method: "POST", body: JSON.stringify(body) }, token,
    );
  },
  resetPassword(token: string, id: string) {
    return request<{ ok: boolean; initial_password: string }>(
      `/v1/admin/users/${id}/reset-password`, { method: "POST", body: "{}" }, token,
    );
  },
  changePassword(token: string, oldPassword: string, newPassword: string) {
    return request<{ ok: boolean; relogin_required: boolean }>(
      "/v1/auth/change-password",
      { method: "POST", body: JSON.stringify({ old_password: oldPassword, new_password: newPassword }) },
      token,
    );
  },


  // ---- 系统管理：用户 / 角色 / 权限 ----
  adminUsers(token: string, q = "") {
    return request<{ count: number; items: unknown[] }>(
      `/v1/admin/users?q=${encodeURIComponent(q)}`, {}, token,
    );
  },
  adminUser(token: string, id: string) {
    return request<Record<string, unknown>>(`/v1/admin/users/${id}`, {}, token);
  },
  patchUser(token: string, id: string, body: Record<string, unknown>) {
    return request<{ ok: boolean }>(`/v1/admin/users/${id}`, { method: "PATCH", body: JSON.stringify(body) }, token);
  },
  setUserRoles(token: string, id: string, roleIds: string[]) {
    return request<{ ok: boolean }>(`/v1/admin/users/${id}/roles`, {
      method: "PUT",
      body: JSON.stringify({ role_ids: roleIds }),
    }, token);
  },
  adminRoles(token: string) {
    return request<{ count: number; items: unknown[] }>("/v1/admin/roles", {}, token);
  },
  patchRole(token: string, id: string, body: Record<string, unknown>) {
    return request<{ ok: boolean }>(`/v1/admin/roles/${id}`, { method: "PATCH", body: JSON.stringify(body) }, token);
  },
  adminPermissions(token: string) {
    return request<{ count: number; groups: unknown[] }>("/v1/admin/permissions", {}, token);
  },


  // ---- 钉钉扫码登录 ----
  async loginProviders() {
    try {
      return await request<{ dingtalk: boolean; feishu: boolean }>("/v1/auth/providers", {});
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 404) throw error;
      const config = await request<{ enabled: boolean }>("/v1/auth/dingtalk/config", {});
      return { dingtalk: config.enabled, feishu: false };
    }
  },
  feishuAuthorize() {
    return request<{ authorize_url: string }>("/v1/auth/feishu/authorize", { method: "POST" });
  },
  feishuExchange() {
    return request<LoginResult>("/v1/auth/feishu/exchange", { method: "POST" });
  },
  dingtalkQrcode() {
    return request<{ authorize_url: string; state: string }>("/v1/auth/dingtalk/qrcode", { method: "POST" });
  },
  dingtalkExchange(ticket: string) {
    return request<LoginResult>("/v1/auth/dingtalk/exchange", { method: "POST", body: JSON.stringify({ ticket }) });
  },


  // ---- 部门 → 角色映射 ----
  deptRoles(token: string) {
    return request<{ count: number; items: DeptRoleMap[]; roles: { id: string; code: string; label: string }[] }>(
      "/v1/admin/org/dept-roles", {}, token,
    );
  },
  createDeptRole(token: string, body: Record<string, unknown>) {
    return request<{ ok: boolean; id: string }>("/v1/admin/org/dept-roles", { method: "POST", body: JSON.stringify(body) }, token);
  },
  deleteDeptRole(token: string, id: string) {
    return request<{ ok: boolean }>(`/v1/admin/org/dept-roles/${id}`, { method: "DELETE" }, token);
  },


  // ---- 钉钉组织架构 ----
  feishuDirectory(token: string, offset = 0) {
    return request<{
      configured: boolean;
      total: number;
      page_size: number;
      items: { id: string; display_name: string; department: string; status: string }[];
    }>(`/v1/admin/feishu/directory?offset=${offset}`, {}, token);
  },
  feishuSync(token: string) {
    return request<{ departments: number; members: number; created: number }>(
      "/v1/admin/feishu/sync", { method: "POST" }, token,
    );
  },
  dingtalkStatus(token: string) {
    return request<Record<string, unknown>>("/v1/admin/dingtalk/status", {}, token);
  },
  dingtalkSync(token: string) {
    return request<{
      status: string;
      depts_synced: number;
      users_created: number;
      users_updated: number;
      users_disabled: number;
      errors: string[];
      hint?: { reason: string; action: string; egress_ip: string; not_related_to?: string };
    }>(
      "/v1/admin/dingtalk/sync", { method: "POST", body: "{}" }, token,
    );
  },
  dingtalkDepartments(token: string) {
    return request<{ count: number; items: { dept_id: string; parent_id: string; name: string; path: string; members: number }[] }>(
      "/v1/admin/dingtalk/departments", {}, token,
    );
  },
  dingtalkUsers(token: string, q = "", deptId = "", includeChildren = true) {
    const p = new URLSearchParams({ q, include_children: String(includeChildren) });
    if (deptId) p.set("dept_id", deptId);
    return request<{ count: number; items: { id: string; username: string; display_name: string; department: string; mobile: string; status: string; dept_ids: string[] }[] }>(
      `/v1/admin/dingtalk/users?${p.toString()}`, {}, token,
    );
  },


  // ---- 配额与告警 ----
  listQuotas(token: string) {
    return request<{ count: number; items: QuotaRule[]; scopes: string[]; periods: string[] }>(
      "/v1/admin/quotas", {}, token,
    );
  },
  createQuota(token: string, body: Record<string, unknown>) {
    return request<{ ok: boolean }>("/v1/admin/quotas", { method: "POST", body: JSON.stringify(body) }, token);
  },
  updateQuota(token: string, id: string, body: Record<string, unknown>) {
    return request<{ ok: boolean }>(`/v1/admin/quotas/${id}`, { method: "PATCH", body: JSON.stringify(body) }, token);
  },
  deleteQuota(token: string, id: string) {
    return request<{ ok: boolean }>(`/v1/admin/quotas/${id}`, { method: "DELETE" }, token);
  },
  myQuotas(token: string) {
    return request<{ count: number; items: QuotaRule[]; my_open_alerts: number }>("/v1/quotas/me", {}, token);
  },

  // ---- 向量检索（embedding）----
  embeddingConfig(token: string) {
    return request<EmbeddingConfigResp>("/v1/admin/runtime-config/embedding", {}, token);
  },
  saveEmbeddingConfig(token: string, body: Partial<EmbeddingConfigResp> & { api_key?: string }) {
    return request<{ ok: boolean } & EmbeddingConfigResp>(
      "/v1/admin/runtime-config/embedding",
      { method: "PUT", body: JSON.stringify(body) },
      token,
    );
  },
  testEmbedding(token: string) {
    return request<{ ok: boolean; dim?: number; model?: string; error?: string }>(
      "/v1/admin/runtime-config/embedding/test",
      { method: "POST" },
      token,
    );
  },

  // ---- 向量库（vector 模式）----
  vectorStoreConfig(token: string) {
    return request<VectorStoreResp>("/v1/admin/runtime-config/vector-store", {}, token);
  },
  saveVectorStore(token: string, body: Partial<VectorStoreResp> & { api_key?: string }) {
    return request<{ ok: boolean; ready?: boolean }>("/v1/admin/runtime-config/vector-store", { method: "PUT", body: JSON.stringify(body) }, token);
  },
  testVectorStore(token: string) {
    return request<{ ok: boolean; collection?: string; dim?: number; error?: string }>(
      "/v1/admin/runtime-config/vector-store/test",
      { method: "POST" },
      token,
    );
  },

  // ---- 知识库 ----
  kbBases(token: string) {
    return request<{ count: number; items: KbBase[] }>("/v1/admin/kb/bases", {}, token);
  },
  kbCreateBase(token: string, body: { name: string; description: string; chunk_size: number; chunk_overlap: number }) {
    return request<{ ok: boolean; id: string }>(
      "/v1/admin/kb/bases",
      { method: "POST", body: JSON.stringify({ ...body, visibility: "org", data_domain: "" }) },
      token,
    );
  },
  kbDocs(token: string, baseId: string) {
    return request<{ count: number; items: KbDoc[] }>(`/v1/admin/kb/bases/${baseId}/docs`, {}, token);
  },
  kbAddDoc(token: string, baseId: string, body: { title: string; content: string }) {
    return request<{ ok: boolean; id: string; chunks: number; chars: number; duplicated: boolean; note: string }>(
      `/v1/admin/kb/bases/${baseId}/docs`,
      { method: "POST", body: JSON.stringify({ ...body, source: "paste" }) },
      token,
    );
  },
  kbDeleteDoc(token: string, docId: string) {
    return request<{ ok: boolean }>(`/v1/admin/kb/docs/${docId}`, { method: "DELETE" }, token);
  },
  kbUploadDoc(token: string, baseId: string, file: File) {
    const form = new FormData();
    form.append("file", file);
    return request<{ ok: boolean; id: string; chars: number; chunks: number; duplicated: boolean; extract_note: string }>(
      `/v1/admin/kb/bases/${baseId}/docs/upload`,
      { method: "POST", body: form },
      token,
    );
  },
  kbRebuild(token: string, baseId: string) {
    return request<{ ok: boolean; docs: number; chunks: number; chunk_size: number; chunk_overlap: number }>(
      `/v1/admin/kb/bases/${baseId}/rebuild`,
      { method: "POST" },
      token,
    );
  },
  kbSetDocAcl(token: string, docId: string, roles: string[]) {
    return request<{ ok: boolean; restricted_roles: string[] }>(
      `/v1/admin/kb/docs/${docId}/acl`,
      { method: "PATCH", body: JSON.stringify({ restricted_roles: roles }) },
      token,
    );
  },
  kbStats(token: string, days = 7) {
    return request<KbStatsResp>(`/v1/admin/kb/stats?days=${days}`, {}, token);
  },
  kbSearch(token: string, body: { query: string; base_ids: string[]; top_k: number }) {
    return request<{ count: number; items: KbHit[]; note?: string }>(
      "/v1/kb/search",
      { method: "POST", body: JSON.stringify(body) },
      token,
    );
  },

  // ---- 运行时保护参数（并发/熔断/重试/降级）：改完 5 秒生效 ----
  runtimeConfig(token: string) {
    return request<RuntimeConfigResp>("/v1/admin/runtime-config", {}, token);
  },
  saveRuntimeConfig(token: string, body: ResilienceConfig) {
    return request<{ ok: boolean; config: ResilienceConfig; note: string }>(
      "/v1/admin/runtime-config",
      { method: "PUT", body: JSON.stringify(body) },
      token,
    );
  },
  listQuotaAlerts(token: string, status: "open" | "all" = "open") {
    return request<{ count: number; items: QuotaAlert[]; open: number }>(
      `/v1/admin/quota-alerts?status=${status}`, {}, token,
    );
  },
  ackQuotaAlert(token: string, id: string) {
    return request<{ ok: boolean }>(`/v1/admin/quota-alerts/${id}/ack`, { method: "POST" }, token);
  },


  // ---- Agent 管理 ----
  listAgentsAdmin(token: string) {
    return request<{ count: number; items: AgentAdmin[]; roles: string[] }>("/v1/admin/agents", {}, token);
  },
  createAgent(token: string, body: Record<string, unknown>) {
    return request<{ ok: boolean }>("/v1/admin/agents", { method: "POST", body: JSON.stringify(body) }, token);
  },
  updateAgent(token: string, name: string, body: Record<string, unknown>) {
    return request<{ ok: boolean }>(`/v1/admin/agents/${name}`, { method: "PATCH", body: JSON.stringify(body) }, token);
  },
  deleteAgent(token: string, name: string) {
    return request<{ ok: boolean }>(`/v1/admin/agents/${name}`, { method: "DELETE" }, token);
  },
  agentVersions(token: string, name: string) {
    return request<AgentVersionsResp>(`/v1/admin/agents/${name}/versions`, {}, token);
  },
  agentCreateVersion(token: string, name: string, note: string) {
    return request<{ ok: boolean; created: boolean; version: number; note: string }>(
      `/v1/admin/agents/${name}/versions`,
      { method: "POST", body: JSON.stringify({ note }) },
      token,
    );
  },
  agentPublish(token: string, name: string, version: number) {
    return request<{ ok: boolean; published_version: number; eval_gate?: { run_id: string; total: number; passed: number; failed: number } | null }>(
      `/v1/admin/agents/${name}/versions/${version}/publish`,
      { method: "POST" },
      token,
    );
  },
  agentRollback(token: string, name: string, version: number) {
    return request<{ ok: boolean; new_version: number; published_version: number }>(
      `/v1/admin/agents/${name}/versions/${version}/rollback`,
      { method: "POST" },
      token,
    );
  },
  agentDiff(token: string, name: string, a: number, b: number) {
    return request<{ changes: { field: string; before: unknown; after: unknown }[] }>(
      `/v1/admin/agents/${name}/versions/${a}/diff/${b}`,
      {},
      token,
    );
  },


  login(username: string, password: string): Promise<LoginResult> {
    return request<LoginResult>("/v1/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    });
  },

  me(token: string): Promise<{ user: User; roles: string[]; permissions: string[] }> {
    return request("/v1/auth/me", {}, token);
  },

  // ---- 用量 ----
  myUsage(token: string, days = 30): Promise<UsageOverview> {
    return request<UsageOverview>(`/v1/usage/me?days=${days}`, {}, token);
  },

  adminUsageBy(token: string, groupBy: string, days = 30) {
    return request<{ items: { group: string; calls: number; total_tokens: number }[]; total_tokens: number; total_calls: number }>(
      `/v1/admin/usage/summary?days=${days}&group_by=${groupBy}`,
      {},
      token,
    );
  },


  difyApps(token: string) {
    return request<{ count: number; items: DifyAppItem[] }>("/v1/admin/dify/apps", {}, token);
  },

  difySync(token: string) {
    return request<{
      ok: boolean;
      created: number;
      updated: number;
      need_key: { app_id: string; name: string; tool_name: string }[];
      errors: { app: string; error: string }[];
      total: number;
      reason?: string;
    }>("/v1/admin/dify/sync", { method: "POST" }, token);
  },

  difyPatchApp(token: string, appId: string, body: { api_key?: string; enabled?: boolean; tool_name?: string }) {
    return request<DifyAppItem>(`/v1/admin/dify/apps/${appId}`, { method: "PUT", body: JSON.stringify(body) }, token);
  },

  difyRefreshSchema(token: string, appId: string) {
    return request<{ app_id: string; input_schema: Record<string, unknown> }>(
      `/v1/admin/dify/apps/${appId}/schema`,
      { method: "POST" },
      token,
    );
  },

  /** Agent 观测：按 Agent 聚合执行/延迟/token/成本 */
  agentObservability(token: string, days = 7) {
    return request<AgentObservability>(`/v1/admin/observability/agents?days=${days}`, { method: "GET" }, token);
  },

  // ---------- 监控指标与告警 ----------

  /** 窗口指标：按维度分组的 QPS/P95/错误率/单位成本 */
  metricsSummary(token: string, window: number, groupBy: string) {
    return request<MetricSummary>(`/v1/admin/metrics/summary?window=${window}&group_by=${groupBy}`, {}, token);
  },

  alertRules(token: string) {
    return request<{ rules: AlertRuleItem[] }>("/v1/admin/alerts/rules", {}, token);
  },
  createAlertRule(
    token: string,
    body: {
      name: string;
      metric: string;
      threshold: number;
      window_s: number;
      min_calls: number;
      filter_vendor?: string;
      filter_model?: string;
      filter_agent?: string;
      filter_app?: string;
      enabled?: boolean;
      notify?: boolean;
    },
  ) {
    return request<AlertRuleItem>("/v1/admin/alerts/rules", { method: "POST", body: JSON.stringify(body) }, token);
  },
  patchAlertRule(token: string, id: string, body: Partial<{ threshold: number; enabled: boolean; notify: boolean; name: string; min_calls: number; window_s: number }>) {
    return request<AlertRuleItem>(`/v1/admin/alerts/rules/${id}`, { method: "PATCH", body: JSON.stringify(body) }, token);
  },
  deleteAlertRule(token: string, id: string) {
    return request<{ ok: string }>(`/v1/admin/alerts/rules/${id}`, { method: "DELETE" }, token);
  },
  alertEvents(token: string, state = "", limit = 50) {
    return request<AlertEventList>(`/v1/admin/alerts/events?state=${state}&limit=${limit}`, {}, token);
  },
  ackAlertEvent(token: string, id: string) {
    return request<AlertEventItem>(`/v1/admin/alerts/events/${id}/ack`, { method: "POST" }, token);
  },
  closeAlertEvent(token: string, id: string) {
    return request<AlertEventItem>(`/v1/admin/alerts/events/${id}/close`, { method: "POST" }, token);
  },

  // ---------- 评测门禁（M2） ----------

  evalCases(token: string, agentName = "") {
    return request<{ items: EvalCaseItem[] }>(`/v1/admin/evals/cases?agent_name=${encodeURIComponent(agentName)}`, {}, token);
  },
  createEvalCase(
    token: string,
    body: { agent_name: string; name: string; level: string; scorer: string; input: string; expected: string; enabled?: boolean },
  ) {
    return request<{ ok: boolean; case: EvalCaseItem }>("/v1/admin/evals/cases", { method: "POST", body: JSON.stringify(body) }, token);
  },
  deleteEvalCase(token: string, id: string) {
    return request<{ ok: boolean }>(`/v1/admin/evals/cases/${id}`, { method: "DELETE" }, token);
  },
  triggerEvalRun(token: string, agentName: string, level: string) {
    return request<{ ok: boolean; run: EvalRunItem }>(
      "/v1/admin/evals/runs",
      { method: "POST", body: JSON.stringify({ agent_name: agentName, level }) },
      token,
    );
  },
  evalRuns(token: string, agentName = "", limit = 50) {
    return request<{ items: EvalRunItem[] }>(`/v1/admin/evals/runs?agent_name=${encodeURIComponent(agentName)}&limit=${limit}`, {}, token);
  },
  evalRunDetail(token: string, runId: string) {
    return request<{ run: EvalRunItem }>(`/v1/admin/evals/runs/${runId}`, {}, token);
  },

  /** 审批编排卡点：通过则从卡点继续，驳回则终止 */
  decideFlowGate(token: string, runId: string, approve: boolean, note = "") {
    return request<FlowRunResult>(
      `/v1/flows/runs/${runId}/gate`,
      { method: "POST", body: JSON.stringify({ approve, note }) },
      token,
    );
  },

  adminTraces(token: string, days = 7, onlyError = false, limit = 50, before = "", beforeId = "") {
    return request<{
      count: number;
      total: number;
      has_more: boolean;
      next_before: string;
      next_id: string;
      items: TraceItem[];
    }>(
      `/v1/admin/traces?days=${days}&only_error=${onlyError}&limit=${limit}` +
        `&before=${encodeURIComponent(before)}&before_id=${encodeURIComponent(beforeId)}`,
      {},
      token,
    );
  },

  adminTraceDetail(token: string, traceId: string) {
    return request<TraceDetail>(`/v1/admin/traces/${traceId}`, {}, token);
  },

  costBill(token: string, month: string, groupBy: string) {
    return request<CostBill>(
      `/v1/admin/cost/bill?month=${encodeURIComponent(month)}&group_by=${encodeURIComponent(groupBy)}`,
      {},
      token,
    );
  },

  costSummary(token: string, days = 30) {
    return request<CostSummaryResp>(`/v1/admin/usage/cost?days=${days}`, {}, token);
  },
  modelPrices(token: string) {
    return request<{ count: number; items: PriceItem[]; unpriced_models: string[] }>(
      "/v1/admin/model-prices",
      {},
      token,
    );
  },
  addModelPrice(token: string, body: { model_id: string; input_per_mtok: number; output_per_mtok: number; note?: string }) {
    return request<{ ok: boolean; id: string; note: string }>(
      "/v1/admin/model-prices",
      { method: "POST", body: JSON.stringify(body) },
      token,
    );
  },
  adminUsage(token: string, days = 30): Promise<UsageOverview> {
    return request<UsageOverview>(`/v1/admin/usage/overview?days=${days}`, {}, token);
  },

  // ---- 虚拟 API Key ----
  listKeys(token: string) {
    return request<{ count: number; items: ApiKeyInfo[] }>("/v1/keys", {}, token);
  },

  createKey(token: string, name: string, expiresInDays = 0) {
    return request<ApiKeyCreated>(
      "/v1/keys",
      { method: "POST", body: JSON.stringify({ name, expires_in_days: expiresInDays }) },
      token,
    );
  },

  revokeKey(token: string, id: string) {
    return request<{ ok: boolean }>(`/v1/keys/${id}`, { method: "DELETE" }, token);
  },

  // ---- MCP 服务发布（管理员） ----
  saveMcpSystem(token: string, body: import("./types").McpSystem, createOnly = false) {
    return request<{ ok: boolean }>(
      `/v1/admin/mcp/systems/${body.name}${createOnly ? "?create_only=true" : ""}`,
      { method: "PUT", body: JSON.stringify(body) },
      token,
    );
  },

  publishMcpServer(token: string, body: Record<string, unknown>) {
    return request<{ ok: boolean; name: string; auth_secret_hint: string }>(
      "/v1/admin/mcp/servers",
      { method: "POST", body: JSON.stringify(body) },
      token,
    );
  },

  getMcpServer(token: string, name: string) {
    return request<Record<string, unknown>>(`/v1/admin/mcp/servers/${name}`, {}, token);
  },

  mcpServerDetail(token: string, name: string) {
    return request<Record<string, unknown>>(`/v1/admin/mcp/servers/${name}`, {}, token);
  },

  updateMcpServer(token: string, name: string, body: Record<string, unknown>) {
    return request<{ ok: boolean; name: string; auth_secret_hint: string; published_tools?: string[] | null }>(
      `/v1/mcp/servers/${name}`,
      { method: "PATCH", body: JSON.stringify(body) },
      token,
    );
  },

  deleteMcpServer(token: string, name: string) {
    return request<{ ok: boolean; name: string; from_config: boolean }>(
      `/v1/mcp/servers/${name}`,
      { method: "DELETE" },
      token,
    );
  },

  async testMcpServer(token: string, name: string) {
    const data = await request<{
      ok: boolean;
      status: string;
      version: string;
      tool_count: number;
      tools?: Omit<import("./types").McpToolInfo, "callable">[] | null;
      error: string;
      auth_type: string;
      auth_ok: boolean | null;
      auth_hint: string;
    }>(
      `/v1/admin/mcp/servers/${name}/test`,
      { method: "POST" },
      token,
    );
    return { ...data, tools: Array.isArray(data.tools) ? data.tools : [] };
  },

  trialRestTool(token: string, name: string, args: Record<string, unknown>) {
    return request<{ ok: boolean; result: unknown; elapsed_ms: number }>(
      `/v1/admin/mcp/servers/${name}/trial`,
      { method: "POST", body: JSON.stringify({ arguments: args }) },
      token,
    );
  },

  // ---- 模型订阅 ----
  availableModels(token: string): Promise<AvailableModels> {
    return request<AvailableModels>("/v1/models/available", {}, token);
  },

  subscribeModel(token: string, modelId: string, note = "") {
    return request<{ ok: boolean; status: string }>(
      `/v1/models/${modelId}/subscribe`,
      { method: "POST", body: JSON.stringify({ note }) },
      token,
    );
  },

  unsubscribeModel(token: string, modelId: string) {
    return request<{ ok: boolean }>(`/v1/models/${modelId}/subscribe`, { method: "DELETE" }, token);
  },

  adminSubscriptions(token: string, status = "pending") {
    return request<{ count: number; items: SubscriptionRequest[] }>(
      `/v1/admin/subscriptions?status=${status}`,
      {},
      token,
    );
  },

  decideSubscription(token: string, subId: string, approve: boolean) {
    return request<{ ok: boolean; status: string }>(
      `/v1/admin/subscriptions/${subId}/decide`,
      { method: "POST", body: JSON.stringify({ approve }) },
      token,
    );
  },

  // ---- 技能 ----
  listSkills(token: string): Promise<SkillList> {
    return request<SkillList>("/v1/skills", {}, token);
  },

  // ---- MCP 广场 ----
  async marketServers(token: string, includeDisabled = false) {
    // Rolling upgrades can serve the new UI with a gateway that predates business systems.
    const data = await request<Omit<McpMarket, "systems"> & { systems?: McpMarket["systems"] | null }>(
      `/v1/mcp/servers${includeDisabled ? "?include_disabled=true" : ""}`,
      {},
      token,
    );
    if (Array.isArray(data.systems)) return { ...data, systems: data.systems, supportsSystemManagement: true };
    return { ...data, systems: [], supportsSystemManagement: false };
  },

  invokeTool(token: string, name: string, args: Record<string, unknown>) {
    return request<{ ok: boolean; result: unknown; elapsed_ms: number; error?: unknown }>(
      `/v1/tools/${name}`,
      { method: "POST", body: JSON.stringify({ arguments: args }) },
      token,
    );
  },

  // ---- 模型设置（需 admin:model:*）----
  adminVendors(token: string): Promise<{ count: number; items: VendorAdmin[] }> {
    return request("/v1/admin/model-vendors", {}, token);
  },

  createVendor(token: string, body: Partial<VendorAdmin> & { name: string; base_url: string; api_key?: string }) {
    return request<VendorAdmin>("/v1/admin/model-vendors", { method: "POST", body: JSON.stringify(body) }, token);
  },

  updateVendor(token: string, id: string, body: Record<string, unknown>) {
    return request<VendorAdmin>(`/v1/admin/model-vendors/${id}`, { method: "PATCH", body: JSON.stringify(body) }, token);
  },

  deleteVendor(token: string, id: string) {
    return request<{ ok: boolean }>(`/v1/admin/model-vendors/${id}`, { method: "DELETE" }, token);
  },

  testVendor(token: string, id: string) {
    return request<{ ok: boolean; status: number; model: string; detail: string }>(
      `/v1/admin/model-vendors/${id}/test`,
      { method: "POST" },
      token,
    );
  },

  adminModels(token: string): Promise<{ count: number; items: ModelAdmin[] }> {
    return request("/v1/admin/models", {}, token);
  },

  createModel(token: string, body: Record<string, unknown>) {
    return request<ModelAdmin>("/v1/admin/models", { method: "POST", body: JSON.stringify(body) }, token);
  },

  updateModel(token: string, id: string, body: Record<string, unknown>) {
    return request<ModelAdmin>(`/v1/admin/models/${id}`, { method: "PATCH", body: JSON.stringify(body) }, token);
  },

  setDefaultModel(token: string, id: string) {
    return request<{ ok: boolean; default: string }>(
      `/v1/admin/models/${id}/default`,
      { method: "POST" },
      token,
    );
  },

  deleteModel(token: string, id: string) {
    return request<{ ok: boolean }>(`/v1/admin/models/${id}`, { method: "DELETE" }, token);
  },

  listModels(token: string): Promise<ModelCatalog> {
    return request<ModelCatalog>("/v1/models", {}, token);
  },

  listSessions(token: string): Promise<{ count: number; items: Session[] }> {
    return request("/v1/sessions", {}, token);
  },

  listMessages(token: string, sessionId: string): Promise<{ count: number; items: StoredMessage[] }> {
    return request(`/v1/sessions/${sessionId}/messages`, {}, token);
  },

  renameSession(token: string, sessionId: string, title: string): Promise<Session> {
    return request(`/v1/sessions/${sessionId}`, { method: "PATCH", body: JSON.stringify({ title }) }, token);
  },

  deleteSession(token: string, sessionId: string): Promise<{ ok: boolean }> {
    return request(`/v1/sessions/${sessionId}`, { method: "DELETE" }, token);
  },
};

/** 解析 SSE 帧：`event: x` + `data: {...}` */
function parseFrame(raw: string): ChatEvent | null {
  let dataLine = "";
  for (const line of raw.split("\n")) {
    if (line.startsWith("data:")) dataLine += line.slice(5).trim();
  }
  if (!dataLine) return null;
  try {
    return JSON.parse(dataLine) as ChatEvent;
  } catch {
    return null;
  }
}

/**
 * 流式对话。用 fetch + ReadableStream 而非 EventSource —— EventSource 不支持 POST 与自定义头。
 */
export async function* streamChat(
  token: string,
  payload: { message: string; session_id?: string | null; model?: string | null },
  signal?: AbortSignal,
): AsyncGenerator<ChatEvent> {
  yield* streamSSE("/v1/chat", token, payload, signal);
}

/** 多 Agent 协同：把一件事做完（拆解→分工→复核→汇总）。 */
export async function* streamTask(
  token: string,
  payload: { task: string; session_id?: string | null; model?: string | null },
  signal?: AbortSignal,
): AsyncGenerator<ChatEvent> {
  yield* streamSSE("/v1/tasks", token, payload, signal);
}

async function* streamSSE(
  path: string,
  token: string,
  payload: Record<string, unknown>,
  signal?: AbortSignal,
): AsyncGenerator<ChatEvent> {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify(payload),
    signal,
  });

  if (!res.ok) {
    const body = (await res.json().catch(() => null)) as { error?: { code?: string; message?: string } } | null;
    throw new ApiError(body?.error?.message ?? `对话失败 (${res.status})`, body?.error?.code ?? "HTTP_ERROR", res.status);
  }
  if (!res.body) throw new ApiError("浏览器不支持流式响应", "NO_STREAM", 0);

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    let idx = buffer.indexOf("\n\n");
    while (idx >= 0) {
      const frame = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      const ev = parseFrame(frame);
      if (ev) yield ev;
      idx = buffer.indexOf("\n\n");
    }
  }
}
