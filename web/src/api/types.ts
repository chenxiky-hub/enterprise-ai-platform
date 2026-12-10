/**
 * 对话流契约 v1.0.0 —— 与后端 src/eap/chat/events.py 一一对应。
 *
 * 纪律：本文件是"手写镜像"，只允许照抄后端契约，不允许自行发明字段。
 * 后端 GET /v1/chat/contract 会返回机器可读版本，后续接入代码生成后本文件应被替换。
 */

export const EVENT_VERSION = "1.0.0";

export type EventType =
  | "message_start"
  | "reasoning_delta"
  | "text_delta"
  | "tool_call"
  | "tool_result"
  | "search_result"
  | "done"
  | "error";

interface Envelope {
  v: string;
  seq: number;
  session_id: string;
  run_id: string;
  trace_id: string;
}

export type ChatEvent =
  | (Envelope & {
      type: "message_start";
      model: string;
      model_name: string;
      vendor: string;
      reasoning: boolean;
      provider: string;
      title: string;
    })
  | (Envelope & { type: "run_start"; task: string; agents: string[]; model: string })
  | (Envelope & { type: "step_start"; kind: string; agent: string; title: string; display_name?: string })
  | (Envelope & {
      type: "step_end";
      kind: string;
      agent: string;
      status: string;
      title: string;
      summary?: string;
      tokens?: number;
      latency_ms?: number;
      sufficient?: boolean;
      missing?: string;
      warnings?: string[];
    })
  | (Envelope & { type: "run_end"; steps: number; elapsed_ms: number; sufficient?: boolean })
  | (Envelope & { type: "reasoning_delta"; text: string; index: number })
  | (Envelope & { type: "text_delta"; text: string })
  | (Envelope & {
      type: "tool_call";
      tool: string;
      args?: Record<string, unknown>;
      /** 旧版任务模式事件用的字段名，保留兼容 */
      arguments?: Record<string, unknown>;
      status?: string;
    })
  | (Envelope & { type: "tool_result"; tool: string; ok: boolean; data?: unknown; elapsed_ms: number })
  | (Envelope & { type: "search_result"; query: string; items: unknown[] })
  | (Envelope & {
      type: "degraded";
      message: string;
      static?: boolean;
      from_vendor?: string;
      from_model?: string;
      to_vendor?: string;
      to_model?: string;
    })
  | (Envelope & {
      type: "done";
      message: string;
      elapsed_ms: number;
      usage: { prompt_tokens: number; completion_tokens: number };
      provider: string;
      /** 本条回答是否由降级/兜底服务（主模型不可用），以及实际服务的模型 */
      degraded?: boolean;
      served_vendor?: string;
      served_model?: string;
    })
  | (Envelope & { type: "error"; code: string; message: string });

export interface User {
  id: string;
  username: string;
  user_type: "dingtalk_employee" | "external" | "local";
  display_name: string;
  department: string;
  company_name: string;
  email?: string;
  mobile?: string;
  data_scope: string;
  is_superuser: boolean;
  must_change_password?: boolean;
}

export interface LoginResult {
  /** 登录即返回的权限集合（省一次 /me 往返）；老后端可能没有 */
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
  user: User;
  permissions?: string[];
}

/** 管理端：厂商（key 永远只有 hint） */
export interface VendorAdmin {
  id: string;
  name: string;
  base_url: string;
  api_key_hint: string;
  has_key: boolean;
  enabled: boolean;
  timeout_s: number;
  extra_headers: Record<string, string>;
}

/** 管理端：模型目录项 */
export interface ModelAdmin {
  id: string;
  vendor_id: string;
  vendor: string;
  model_name: string;
  label: string;
  aliases: string[];
  reasoning: boolean;
  enabled: boolean;
  published: boolean;
  sort_order: number;
  is_default: boolean;
}

/** 用量看板 */
export interface UsageBucket {
  label?: string;
  group: string;
  calls: number;
  tokens: number;
}

export interface UsageOverview {
  days: number;
  scope: "me" | "all";
  total_calls: number;
  total_tokens: number;
  prompt_tokens: number;
  completion_tokens: number;
  estimated_calls: number;
  by_day: UsageBucket[];
  by_model: UsageBucket[];
  by_key?: { name: string; key_id: string; calls: number; total_tokens: number }[];
  by_client: UsageBucket[];
  by_source: UsageBucket[];
  by_user?: UsageBucket[];
}

/** 虚拟 API Key（明文只在创建响应里出现一次） */
export interface ApiKeyInfo {
  id: string;
  name: string;
  prefix: string;
  status: "active" | "revoked";
  allowed_models: string[];
  created_at: string | null;
  last_used_at: string | null;
  expires_at: string | null;
}

export interface ApiKeyCreated {
  ok: boolean;
  key: string;
  item: ApiKeyInfo;
  notice: string;
}

/** 订阅广场里的一个模型 */
export interface AvailableModel {
  id: string;
  label: string;
  vendor: string;
  vendor_display: string;
  model_name: string;
  reasoning: boolean;
  status: "none" | "pending" | "active" | "rejected" | "revoked";
  status_label: string;
  is_default: boolean;
}

export interface AvailableModels {
  count: number;
  subscribed: number;
  items: AvailableModel[];
}

export interface SubscriptionRequest {
  id: string;
  user_id: string;
  /** 申请人姓名（后端 join users 得出，缺省时退回 user_id） */
  user_name?: string;
  department?: string;
  model_id: string;
  model_label: string;
  status: string;
  note: string;
  created_at: string | null;
  decided_by: string;
}

/** 技能：提示词 + 建议工具的任务模板 */
export interface SkillInfo {
  id: string;
  name: string;
  description: string;
  category: string;
  prompt: string;
  tools: string[];
  enabled: boolean;
  sort_order: number;
}

export interface SkillList {
  count: number;
  categories: string[];
  items: SkillInfo[];
}

/** MCP 广场：一个工具 */
export interface McpToolInfo {
  name: string;
  description: string;
  risk: "read" | "write";
  input_schema: Record<string, unknown>;
  /** 当前登录用户是否能调用（无权限也会展示，便于申请） */
  callable: boolean;
}

/** MCP 广场：一个服务 */
export interface McpServerInfo {
  name: string;
  system_name: string | null;
  transport?: string;
  display_name: string;
  description: string;
  category: string;
  owner: string;
  docs_url: string;
  status: "online" | "offline" | "disabled" | "unknown";
  health_error: string;
  version: string;
  tool_count: number;
  callable_count: number;
  tools: McpToolInfo[];
}

export interface McpSystem {
  name: string;
  display_name: string;
  environment: string;
  owner: string;
  enabled: boolean;
}

export interface McpMarket {
  count: number;
  categories: string[];
  items: McpServerInfo[];
  systems: McpSystem[];
  supports_rest_tools?: boolean;
}

export interface RestToolDefinition {
  name: string;
  description: string;
  health_path: string;
  response_path: string;
  parameters: {
    name: string;
    query_name: string;
    type: "string" | "integer" | "number" | "boolean";
    description: string;
    required: boolean;
  }[];
}

/** 模型目录项：前端下拉里的一行 */
export interface ModelInfo {
  id: string;
  label: string;
  vendor: string;
  model: string;
  aliases: string[];
  reasoning: boolean;
  is_default: boolean;
}

export interface ModelCatalog {
  default: string;
  count: number;
  vendors: string[];
  items: ModelInfo[];
  /** 厂商已配但还没有模型时为 true */
  needs_setup?: boolean;
}

export interface Session {
  id: string;
  title: string;
  model: string;
  message_count: number;
  created_at: string;
  updated_at: string;
}

export interface StoredMessage {
  id: number;
  role: "user" | "assistant" | "system";
  content: string;
  name: string | null;
  created_at: string;
  trace_id?: string;
}

/** 前端渲染用的消息（含流式中间态） */
export interface TaskStep {
  agent: string;
  kind: "plan" | "delegate" | "review";
  title: string;
  status: "running" | "ok" | "error" | "skipped";
  summary?: string;
  tokens?: number;
  latencyMs?: number;
}

export interface ChatMessage {
  key: string;
  /** 数据库消息 id（历史消息才有）；实时消息用 traceId 评价 */
  id?: number;
  role: "user" | "assistant";
  content: string;
  reasoning: string;
  reasoningCount: number;
  tools: ToolState[];
  /** 多 Agent 任务的步骤时间线（任务模式才有） */
  steps?: TaskStep[];
  streaming: boolean;
  /** 本条回答是否经过降级/静态兜底（主模型不可用） */
  degraded?: boolean;
  /** 降级说明（"已降级到 xxx"），仅用于悬浮提示/角标 */
  degradedNote?: string;
  /** 本条回答的链路 ID（来自 SSE / 历史消息），用于排查与回放 */
  traceId?: string;
  /** 消息时间（ISO，UTC）；界面按本地时区显示在头像上方 */
  createdAt?: string;
  provider?: string;
  /** 实际厂商与模型（回答"谁生成的"这个问题的唯一可信来源） */
  vendor?: string;
  modelName?: string;
  error?: string;
}

export interface ToolState {
  tool: string;
  args: Record<string, unknown>;
  status: "running" | "ok" | "error";
  data?: unknown;
  elapsedMs?: number;
  cached?: boolean;
}

export class ApiError extends Error {
  code: string;
  status: number;
  constructor(message: string, code = "UNKNOWN", status = 0) {
    super(message);
    this.code = code;
    this.status = status;
  }
}

/** Agent 管理（含提示词与工具白名单） */
export interface AgentAdmin {
  name: string;
  display_name: string;
  role: string;
  description: string;
  system_prompt: string;
  allowed_tools: string[];
  max_rounds: number;
  enabled: boolean;
  sort_order: number;
  published_version: number;
}

/** 配额规则（含实时用量） */
export interface QuotaRule {
  id: string;
  scope: "vendor" | "user" | "app" | "dept";
  scope_id: string;
  scope_label: string;
  period: "day" | "month";
  token_limit: number;
  cost_limit: number;
  alert_pcts: number[];
  enabled: boolean;
  note: string;
  used_tokens: number;
  used_pct: number;
  used_cost: number;
  budget_pct: number;
}

export interface QuotaAlert {
  id: string;
  scope: string;
  scope_id: string;
  scope_label: string;
  period_key: string;
  threshold_pct: number;
  used_tokens: number;
  limit_tokens: number;
  used_cost: number;
  limit_cost: number;
  level: "warn" | "block" | "budget";
  acknowledged_at: string | null;
  created_at: string | null;
}

/** 部门 → 角色映射 */
export interface DeptRoleMap {
  id: string;
  dept_id: string;
  dept_name: string;
  dept_path: string;
  role_id: string;
  role_code: string;
  role_label: string;
  include_children: boolean;
  enabled: boolean;
  note: string;
}

export interface TraceItem {
  trace_id: string;
  started_at: string;
  ended_at: string;
  duration_ms: number;
  status: string;
  user_id: string;
  session_id: string;
  entry: string;
  model: string;
  model_calls: number;
  tokens: number;
  events: number;
  runs: number;
  main_kind: string;
}

export interface TraceSpan {
  layer: string;
  at: string;
  title: string;
  status: string;
  duration_ms: number;
  tokens: number;
  detail: Record<string, unknown>;
}

export interface TraceDetail {
  trace_id: string;
  user_id: string;
  session: {
    session_id: string;
    title: string;
    owner: string;
    model: string;
    message_count: number;
    created_at: string;
    updated_at: string;
  } | null;
  summary: {
    spans: number;
    errors: number;
    model_calls: number;
    tool_calls: number;
    prompt_tokens: number;
    completion_tokens: number;
    total_tokens: number;
    started_at: string;
    ended_at: string;
  };
  spans: TraceSpan[];
  dify_nodes: {
    run_id: string;
    span_id: string;
    parent_span_id: string;
    depth: number;
    name: string;
    node_type: string;
    status: string;
    duration_ms: number;
    tokens: number;
    error: string;
    inputs: string;
    outputs: string;
  }[];
  workflow_run_ids: string[];
  content_visible?: boolean;
  contents: {
    role: string;
    entry: string;
    model: string;
    content: string;
    chars: number;
    truncated: boolean;
    redacted: boolean;
    at: string;
  }[];
  messages: { at: string; role: string; content: string; run_id: string }[];
}

export interface DifyAppItem {
  id: string;
  app_id: string;
  name: string;
  mode: string;
  tool_name: string;
  enabled: boolean;
  has_key: boolean;
  api_key_masked: string;
  input_schema: { properties?: Record<string, { type?: string; description?: string }>; required?: string[] };
  last_sync_at: string;
  sync_error: string;
}

/** 运行时保护参数：界面可改，服务端 5 秒热生效 */
export interface ResilienceConfig {
  concurrency_per_vendor: number;
  queue_timeout_s: number;
  breaker_fail_threshold: number;
  breaker_cooldown_s: number;
  retry_max: number;
  retry_base_ms: number;
  fallback_model: string;
}

export interface VendorHealth {
  inflight: number;
  limit: number;
  failures: number;
  breaker_open: boolean;
  recover_in_s: number;
}

export interface RuntimeConfigResp {
  config: ResilienceConfig;
  vendors: Record<string, VendorHealth>;
  note: string;
}

/** 知识库：库 / 文档 / 检索命中 */
export interface KbBase {
  id: string;
  name: string;
  description: string;
  data_domain: string;
  visibility: "org" | "private";
  retrieval_mode: "fulltext" | "hybrid" | "vector";
  chunk_size: number;
  chunk_overlap: number;
  enabled: boolean;
  docs: number;
  chunks: number;
  chars: number;
}

export interface KbDoc {
  id: string;
  title: string;
  source: string;
  chars: number;
  chunk_count: number;
  status: string;
  created_at: string;
  restricted_roles?: string[];
}

export interface KbHit {
  chunk_id: string;
  doc_id: string;
  base_id: string;
  title: string;
  heading: string;
  seq: number;
  text: string;
  score: number;
  citation: string;
}

/** 向量检索配置：key 只回末 4 位 */
export interface EmbeddingConfigResp {
  ok?: boolean;
  enabled: boolean;
  base_url: string;
  model: string;
  dim: number;
  weight: number;
  vendor_id: string;
  api_key_masked: string;
  has_key: boolean;
  ready: boolean;
}

/** 外部向量库（Qdrant 兼容） */
export interface VectorStoreResp {
  ok?: boolean;
  ready?: boolean;
  enabled: boolean;
  base_url: string;
  collection: string;
  dim: number;
  api_key_masked: string;
  has_key: boolean;
}

/** 知识库检索分析 */
export interface KbStatsResp {
  days: number;
  total: number;
  zero_hit: number;
  hit_rate: number;
  avg_latency_ms: number;
  vec_used_ratio: number;
  top_queries: { query: string; count: number; avg_score: number }[];
  zero_hit_queries: { query: string; count: number }[];
}

/** Agent 版本 */
export interface AgentVersionItem {
  id: string;
  version: number;
  status: "draft" | "published" | "archived";
  note: string;
  created_by: string;
  created_at: string;
  hash: string;
  snapshot: Record<string, unknown>;
}

export interface AgentVersionsResp {
  agent: string;
  published_version: number;
  count: number;
  items: AgentVersionItem[];
}

/** 金额归因 */
export interface CostSummaryResp {
  days: number;
  total_cost: number;
  total_calls: number;
  total_tokens: number;
  unpriced_calls: number;
  priced_ratio: number;
  successful_runs: number;
  cost_per_successful_run: number;
  assistant_messages: number;
  cost_per_message: number;
  by_entry: { entry: string; calls: number; cost: number }[];
  by_model: { model: string; calls: number; cost: number }[];
  by_user: { user: string; calls: number; cost: number }[];
}

export interface PriceItem {
  model_id: string;
  display_name: string;
  vendor: string;
  input_per_mtok: number;
  output_per_mtok: number;
  input_cache_per_mtok: number;
  currency: string;
  effective_from: string;
  note: string;
  history_count: number;
}


/** 审批单（审批与权限中心） */
export interface ApprovalItem {
  id: string;
  kind: "tool_grant" | "perm_grant" | "other";
  target: string;
  reason: string;
  status: "pending" | "approved" | "rejected" | "cancelled";
  requested_by: string;
  requested_name: string;
  decided_by: string;
  decided_name: string;
  decided_at: string | null;
  decision_note: string;
  trace_id: string;
  created_at: string;
}

export interface ApprovalSummary {
  mine_pending: number;
  /** 待我审总数（审批单 + 模型订阅） */
  pending_total: number;
  /** 其中：审批单 */
  approval_pending: number;
  /** 其中：模型订阅（历史流程） */
  model_pending: number;
  can_decide: boolean;
}

export interface GrantedPerm {
  permission_code: string;
  granted_by: string;
  approval_id: string;
  reason: string;
  created_at: string;
  expires_at: string | null;
}

// ── 回答反馈与效果度量
export interface FeedbackReason {
  key: string;
  label: string;
}

export interface FeedbackStats {
  days: number;
  votes: number;
  up: number;
  down: number;
  adoption_rate: number | null;
  coverage: number | null;
  answered: number;
  reasons: { key: string; label: string; count: number }[];
  daily: { date: string; up: number; down: number }[];
  reask: { eligible: number; reasks: number; reask_rate: number; window_s: number; similarity: number };
}

export interface KbQuality {
  days: number;
  total: number;
  strong: number;
  weak: number;
  zero: number;
  strong_rate: number | null;
  weak_rate: number | null;
  zero_rate: number | null;
  latency_p50_ms: number;
  latency_p95_ms: number;
  top_zero: { query: string; count: number }[];
  top_weak: { query: string; count: number }[];
}

// ── 应用维度（B 路线）
export interface AppItem {
  id: string;
  code: string;
  name: string;
  description: string;
  department: string;
  owner_user_id: string;
  status: "active" | "disabled";
  created_at: string | null;
  keys: number;
  usage_30d: { calls: number; tokens: number; cost: number };
}

export interface AppUsageRow {
  app_id: string;
  code: string;
  name: string;
  department: string;
  calls: number;
  tokens: number;
  cost: number;
  avg_cost: number;
  last_at: string | null;
}

export interface DeptCostRow {
  department: string;
  calls: number;
  tokens: number;
  cost: number;
  share: number;
}

export interface DeptCost {
  days: number;
  basis: "app" | "user";
  items: DeptCostRow[];
  total_cost: number;
  unpriced_calls: number;
  unpriced_hint: string;
  backfilled_calls: number;
  backfilled_hint: string;
}

export interface CatalogResp {
  catalog_version: string;
  generated_at: string;
  etag: string;
  platform: { name: string; api_base: string; auth: string; docs: string };
  sections: {
    models: { id: string; label: string; vendor: string; model_name: string }[];
    tools: { server: string; name: string; category: string; docs: string }[];
    knowledge: { id: string; name: string; mode: string; docs: number; chunks: number }[];
    workflows: { id: string; name: string; enabled: boolean }[];
    agents: { id: string; name: string; role: string; published_version: number | string }[];
    endpoints: { method: string; path: string; purpose: string }[];
  };
  versioning: string;
}

// ── 服务编排（DAG）
export interface FlowSummary {
  nodes: number;
  edges: number;
  layers: number;
  max_parallel: number;
  by_type?: Record<string, number>;
}

export interface FlowItem {
  id: string;
  name: string;
  description: string;
  status: "draft" | "published";
  version: number;
  published_at: string | null;
  updated_at: string | null;
  summary: FlowSummary;
  spec: Record<string, unknown> | null;
  published_spec?: Record<string, unknown> | null;
}

export interface FlowStepRow {
  node_id: string;
  type: string;
  layer: number;
  seq: number;
  status: "ok" | "failed" | "skipped" | "gated";
  elapsed_ms: number;
  output: Record<string, unknown> | null;
  error: string;
}

export interface FlowRunResult {
  ok: boolean;
  run: {
    id: string;
    status: "succeeded" | "failed" | "partial" | "waiting" | "rejected";
    version: number;
    mode?: "run" | "rerun" | "node_test";
    trace_id?: string;
    parent_run_id?: string;
    elapsed_ms: number;
    node_count: number;
    ok_count: number;
    failed_count: number;
    skipped_count: number;
    output: Record<string, unknown>;
    error: string;
  };
  steps: FlowStepRow[];
}


export interface AgentObsRow {
  agent: string;
  executions: number;
  failed: number;
  success_rate: number;
  p50_ms: number;
  p95_ms: number;
  tokens: number;
  cost: number;
  cost_calls: number;
  kinds: Record<string, number>;
  top_tools: { tool: string; count: number }[];
  top_errors: { error: string; count: number }[];
  last_at: string | null;
}

export interface AgentObservability {
  window_days: number;
  since: string;
  totals: {
    executions: number;
    failed: number;
    success_rate: number;
    tokens: number;
    cost: number;
    p95_ms: number;
    agents: number;
  };
  agents: AgentObsRow[];
}

// ---------- 监控指标与告警 ----------

export interface MetricGroup {
  calls: number;
  errors: number;
  error_rate: number;
  calls_per_min: number;
  p50_ms: number;
  p95_ms: number;
  tokens: number;
  cost: number;
  cost_per_call: number;
  top_errors: { code: string; count: number }[];
  last_error_trace: string;
  model?: string;
  agent?: string;
  app?: string;
  vendor?: string;
  source?: string;
  entry?: string;
}

export interface MetricSummary {
  window_s: number;
  dims: string[];
  since: string;
  truncated: boolean;
  totals: MetricGroup;
  groups: MetricGroup[];
}

export interface AlertRuleItem {
  id: string;
  name: string;
  metric: string;
  threshold: number;
  window_s: number;
  min_calls: number;
  filter_vendor: string;
  filter_model: string;
  filter_agent: string;
  filter_app: string;
  enabled: boolean;
  notify: boolean;
  created_by: string;
  created_at: string | null;
}

export interface AlertEventItem {
  id: string;
  rule_id: string;
  rule_name: string;
  metric: string;
  metric_label: string;
  threshold: number;
  value: number;
  sample_calls: number;
  window_s: number;
  state: "open" | "ack" | "closed";
  owner: string;
  trace_id: string;
  detail: { top_errors?: { code: string; count: number }[]; p95_ms?: number };
  created_at: string | null;
  ack_at: string | null;
  ack_by: string | null;
  closed_at: string | null;
  closed_by: string | null;
}

export interface AlertEventList {
  events: AlertEventItem[];
  counts: { open: number; ack: number; closed: number };
}

// ---------- 成本账单 ----------

export interface CostBillRow {
  key: string;
  label: string;
  calls: number;
  cost: number;
  tokens: number;
  cached_tokens?: number;
  prompt_tokens?: number;
  cache_hit_rate?: number;
  unpriced_calls: number;
  share: number;
  users?: number;
  budget?: number;
  budget_pct?: number;
}

export interface CostBillTotals {
  cost: number;
  tokens: number;
  calls: number;
  unpriced_calls: number;
  priced_ratio: number;
  cached_tokens?: number;
  prompt_tokens?: number;
  cache_hit_rate?: number;
}

export interface CostBill {
  month: string;
  group_by: "dept" | "agent" | "entry" | "model" | "user";
  label: string;
  range: { start: string; end: string };
  totals: CostBillTotals;
  prev_totals: CostBillTotals;
  cost_delta: number | null;
  rows: CostBillRow[];
  rows_truncated: boolean;
  daily: { date: string; cost: number; calls: number }[];
  days_in_month: number;
}

// ---------- 评测门禁（M2） ----------

export interface EvalCaseItem {
  id: string;
  agent_name: string;
  name: string;
  level: "L1" | "L2";
  scorer: "exact" | "contains" | "llm";
  input: string;
  expected: string;
  enabled: boolean;
  created_by: string;
  created_at: string | null;
  updated_at: string | null;
}

export interface EvalCaseDetailItem {
  case_id: string;
  name: string;
  scorer: string;
  level: string;
  passed: boolean;
  reason: string;
  actual: string;
  trace_id: string;
  latency_ms: number;
}

export interface EvalRunItem {
  id: string;
  agent_name: string;
  version: number;
  trigger: "gate" | "manual";
  level: "L1" | "L2";
  status: string;
  total: number;
  passed: number;
  failed: number;
  pass_rate: number;
  duration_ms: number;
  model_id: string;
  created_by: string;
  created_at: string | null;
  detail?: { cases?: EvalCaseDetailItem[]; error?: string; warnings?: string[] };
}
