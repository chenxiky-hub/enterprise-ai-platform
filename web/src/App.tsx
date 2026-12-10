import { useCallback, useEffect, useRef, useState, useTransition } from "react";
import { Activity, BarChart3, Bell, Boxes, BookOpen, FlaskConical, GitBranch, Bot, Building2, KeyRound, LayoutGrid, LogOut, MessageSquare, Plus, Receipt, Settings2, Shield, Sparkles, Workflow, ClipboardCheck } from "lucide-react";
import { api, tokenStore } from "./api/client";
import type { ChatMessage, LoginResult, ModelInfo, Session, StoredMessage, User } from "./api/types";
import { useChat } from "./hooks/useChat";
import { Suspense, lazy } from "react";
import { LoadingScreen } from "./components/LoadingScreen";
import { ProfileDialog } from "./components/ProfileDialog";
import { hasPerm } from "./lib/perms";

// 按需加载：首屏只带 chat + 布局，管理页在点开时才下载
const SettingsPanel = lazy(() => import("./components/SettingsPanel").then((m) => ({ default: m.SettingsPanel })));
const ApiKeysPanel = lazy(() => import("./views/chat/ApiKeysPanel").then((m) => ({ default: m.ApiKeysPanel })));
const ModelDrawer = lazy(() => import("./views/chat/ModelDrawer").then((m) => ({ default: m.ModelDrawer })));
const ChangePasswordModal = lazy(() => import("./views/UserModals").then((m) => ({ default: m.ChangePasswordModal })));
const AgentsView = lazy(() => import("./views/AgentsView").then((m) => ({ default: m.AgentsView })));
const OrgView = lazy(() => import("./views/OrgView").then((m) => ({ default: m.OrgView })));
const SystemView = lazy(() => import("./views/SystemView").then((m) => ({ default: m.SystemView })));
const TracesView = lazy(() => import("./views/TracesView").then((m) => ({ default: m.TracesView })));
const MonitoringView = lazy(() => import("./views/MonitoringView").then((m) => ({ default: m.MonitoringView })));
const EvalsView = lazy(() => import("./views/EvalsView").then((m) => ({ default: m.EvalsView })));
const KnowledgeView = lazy(() => import("./views/KnowledgeView").then((m) => ({ default: m.KnowledgeView })));
const AppsView = lazy(() => import("./views/AppsView").then((m) => ({ default: m.AppsView })));
const FlowsView = lazy(() => import("./views/FlowsView").then((m) => ({ default: m.FlowsView })));
const WorkflowsView = lazy(() => import("./views/WorkflowsView").then((m) => ({ default: m.WorkflowsView })));
const ApprovalsView = lazy(() => import("./views/ApprovalsView").then((m) => ({ default: m.ApprovalsView })));
const McpView = lazy(() => import("./views/McpView").then((m) => ({ default: m.McpView })));
const UsageView = lazy(() => import("./views/UsageView").then((m) => ({ default: m.UsageView })));
const CostBillView = lazy(() => import("./views/CostBillView").then((m) => ({ default: m.CostBillView })));

import { LoginScreen, warmLoginProviders } from "./components/LoginScreen";
import { SessionSidebar } from "./components/SessionSidebar";
import { MessageBubble } from "./components/MessageBubble";
import { MessageErrorBoundary } from "./components/MessageErrorBoundary";
import { ViewErrorBoundary } from "./components/ViewErrorBoundary";
import { Composer } from "./components/Composer";
import { SkillsView } from "./views/SkillsView";
import { Watermark } from "./components/Watermark";

/** 按厂商分组，便于原生 select 用 optgroup 渲染 */
function groupByVendor(items: ModelInfo[]): [string, ModelInfo[]][] {
  const map = new Map<string, ModelInfo[]>();
  for (const it of items) {
    const arr = map.get(it.vendor) ?? [];
    arr.push(it);
    map.set(it.vendor, arr);
  }
  return [...map.entries()];
}

const SUGGESTIONS = [
  "帮我查下 PO202403210003 到哪了",
  "这个月有哪些待审批的采购单",
  "供应商 SUP-042 最近送货及时率怎么样",
];

function toChatMessage(m: StoredMessage): ChatMessage {
  return {
    key: `db-${m.id}`,
    id: m.id,
    role: m.role === "user" ? "user" : "assistant",
    content: m.content,
    reasoning: "",
    reasoningCount: 0,
    tools: [],
    streaming: false,
    createdAt: m.created_at ?? undefined,
    traceId: m.trace_id || undefined,
  };
}


export default function App() {
  const [auth, setAuth] = useState<{ token: string; user: User } | null>(null);
  const [loginError, setLoginError] = useState<string | null>(null);
  const [pwdNotice, setPwdNotice] = useState<string | null>(null);
  const [booting, setBooting] = useState(true);
  const [pendingProvider, setPendingProvider] = useState<"dingtalk" | "feishu" | null>(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.has("fs_login") || params.has("fs_error")) return "feishu";
    return params.has("dt_ticket") || params.has("dt_error") ? "dingtalk" : null;
  });
  const [sessions, setSessions] = useState<Session[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [model, setModel] = useState("");
  const [taskMode, setTaskMode] = useState(false);
  const [models, setModels] = useState<ModelInfo[]>([]);
  const [needsSetup, setNeedsSetup] = useState(false);
  const [showModels, setShowModels] = useState(false);
  const [showKeys, setShowKeys] = useState(false);
  const [perms, setPerms] = useState<string[]>([]);
  const [roles, setRoles] = useState<string[]>([]);
  // 权限加载完成前不渲染菜单：否则会先只显示"对话"，权限到了菜单再"长出来"
  const [permsLoaded, setPermsLoaded] = useState(false);
  const [showSettings, setShowSettings] = useState(false);
  const [tab, setTab] = useState<
    "knowledge" | "apps" | "flows" | "chat" | "mcp" | "skills" | "agents" | "evals" | "workflows" | "usage" | "cost" | "approvals" | "traces" | "monitor" | "org" | "system"
  >("chat");

  /**
   * 切页必须走 transition。
   *
   * React 18 里，`lazy()` 组件在**同步更新**中挂起会抛 #426
   * （"A component suspended while responding to synchronous input"）——
   * 点击菜单 → setTab 是同步更新 → 新页面的 chunk 还没到 → 直接报错。
   * 用 startTransition 包起来，React 就会保持旧界面 + 显示 fallback，而不是炸掉。
   */
  const [showProfile, setShowProfile] = useState(false);
  const [, startTabTransition] = useTransition();

  /**
   * 所有"会挂载 lazy 组件"的状态变更都必须走 transition。
   *
   * React 18 的规则：lazy 组件在**同步更新**中挂起会抛 #426。
   * 不只是切页（goTab），打开弹窗（API Key / 模型设置 / 模型抽屉）同样会触发——
   * 这两处最容易漏，因为"点按钮"看起来和"切菜单"不是一回事。
   */
  // 从编排页"去链路看"：带着 trace_id 跳到链路页并定位到那一条
  const [focusTrace, setFocusTrace] = useState("");
  const openTrace = useCallback(
    (traceId: string) => {
      setFocusTrace(traceId);
      startTabTransition(() => setTab("traces" as typeof tab));
    },
    // startTabTransition 来自 useTransition，引用稳定
    [],
  );

  const goTab = useCallback((id: typeof tab) => {
    startTabTransition(() => setTab(id));
  }, []);

  const openLazy = useCallback((fn: () => void) => {
    startTabTransition(fn);
  }, []);
  const [pendingPrompt, setPendingPrompt] = useState("");
  const bottomRef = useRef<HTMLDivElement>(null);

  const { messages, streaming, sessionId, send, sendTask, stop, reset, setMessages } = useChat();

  const refreshSessions = useCallback(async (token: string) => {
    const r = await api.listSessions(token);
    setSessions(r.items);
  }, []);

  // 预热企业登录入口
  useEffect(() => {
    warmLoginProviders();
  }, []);

  const loadModels = useCallback(async (token: string) => {
    // 只把"已订阅/已开通"的模型放进下拉；其余在右侧订阅面板里申请
    const av = await api.availableModels(token);
    const usable = av.items
      .filter((m) => m.status === "active")
      .map((m) => ({
        id: m.id,
        label: m.label,
        vendor: m.vendor_display,
        model: m.model_name,
        aliases: [],
        reasoning: m.reasoning,
        is_default: m.is_default,
      }));
    setModels(usable);
    setNeedsSetup(usable.length === 0);
    setModel((prev) => {
      if (prev && usable.some((m) => m.id === prev)) return prev;
      const def = usable.find((m) => m.is_default);
      return def?.id ?? usable[0]?.id ?? "";
    });
  }, []);

  const loadPerms = useCallback(async (token: string) => {
    try {
      const me = await api.me(token);
      setPerms(me.permissions ?? []);
      setRoles(me.roles ?? []);
    } catch {
      // 取不到权限就当作无权限，但不阻塞界面（有 chat 兜底）
      setPerms([]);
    } finally {
      setPermsLoaded(true);
    }
  }, []);

  // 恢复登录态
  useEffect(() => {
    const token = tokenStore.get();
    if (!token) {
      setBooting(false);
      return;
    }
    api
      .me(token)
      .then(async (r) => {
        setAuth({ token, user: r.user });
        // 三件事互不依赖，串行等于白等两个来回
        await Promise.allSettled([loadModels(token), loadPerms(token), refreshSessions(token)]);
      })
      .catch(() => tokenStore.clear())
      .finally(() => setBooting(false));
  }, [refreshSessions, loadModels, loadPerms]);

  // 自动贴底
  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  // 首帧拿到 sessionId 后，新建会话要立刻出现在侧栏
  useEffect(() => {
    if (sessionId && !activeId) setActiveId(sessionId);
  }, [sessionId, activeId]);

  const onLogin = useCallback((r: LoginResult) => {
    setAuth({ token: r.access_token, user: r.user });
    // 登录响应里已经带了权限 → 直接用，省掉一次 /v1/auth/me 往返
    // （只有老版本后端/异常情况才回退去问 /me）
    if (Array.isArray(r.permissions)) {
      setPerms(r.permissions);
      setPermsLoaded(true);
    } else {
      void loadPerms(r.access_token);
    }
    void refreshSessions(r.access_token);
    void loadModels(r.access_token);
  }, [loadPerms, refreshSessions, loadModels]);

  function logout() {
    tokenStore.clear();
    setAuth(null);
    setPerms([]);
    setPermsLoaded(false);
    setSessions([]);
    setActiveId(null);
    reset();
  }

  async function selectSession(id: string) {
    if (!auth) return;
    reset();
    setActiveId(id);
    const r = await api.listMessages(auth.token, id);
    setMessages(r.items.map(toChatMessage));
  }

  function newChat() {
    reset();
    setActiveId(null);
  }

  async function handleSend(text: string) {
    if (!auth) return;
    // 任务模式：多 Agent 协同把一件事做完（拆解→分工→复核→汇总）
    if (taskMode) await sendTask(auth.token, text, activeId, model || null);
    else await send(auth.token, text, activeId, model || null);
    void refreshSessions(auth.token);
  }

  async function handleRename(id: string, title: string) {
    if (!auth) return;
    await api.renameSession(auth.token, id, title);
    void refreshSessions(auth.token);
  }

  async function handleDelete(id: string) {
    if (!auth) return;
    await api.deleteSession(auth.token, id);
    if (activeId === id) newChat();
    void refreshSessions(auth.token);
  }

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const ticket = params.get("dt_ticket");
    const isFeishu = params.has("fs_login") || params.has("fs_error");
    const error = isFeishu
      ? (params.has("fs_error") ? "飞书授权未完成或已过期，请重新登录" : null)
      : params.get("dt_error");
    if (!isFeishu && !ticket && !error) return;

    for (const key of ["dt_ticket", "dt_error", "fs_login", "fs_error"]) params.delete(key);
    const query = params.toString();
    window.history.replaceState({}, "", window.location.pathname + (query ? `?${query}` : "") + window.location.hash);
    if (error) {
      setLoginError(error);
      setPendingProvider(null);
      return;
    }
    let finished = false;
    const timer = window.setTimeout(() => {
      if (finished) return;
      finished = true;
      setLoginError("企业登录超时，请重新登录");
      setPendingProvider(null);
    }, 25000);

    const exchange = isFeishu ? api.feishuExchange() : api.dingtalkExchange(ticket ?? "");
    void exchange.then((result) => {
      if (finished) return;
      tokenStore.set(result.access_token);
      onLogin(result);
    }).catch((e: Error) => {
      if (!finished) setLoginError(e.message);
    }).finally(() => {
      finished = true;
      window.clearTimeout(timer);
      setPendingProvider(null);
    });
  }, [onLogin]);

  if (booting || pendingProvider || (auth && !permsLoaded)) {
    const stage = pendingProvider ?? (auth ? "perms" : "boot");
    return <LoadingScreen stage={stage} />;
  }

  if (!auth) return <LoginScreen onLogin={onLogin} initialError={loginError ?? pwdNotice} />;

  // 水印文案：公司 + 登录名。用登录名而不是显示名——要能定位到"哪个账号导出的"
  const watermarkText = `晨溪科技 · ${auth.user.username || auth.user.display_name || "未知用户"}`;

  const activeTitle = sessions.find((s) => s.id === activeId)?.title ?? "新对话";
  const canManageModels = auth.user.is_superuser || hasPerm(perms, "admin:model:read");

  const MENU_PERM: Record<string, string> = {
    chat: "menu:chat",
    mcp: "menu:mcp",
    skills: "menu:skills",
    agents: "menu:agents",
    evals: "menu:evals",
    usage: "menu:usage",
    cost: "admin:quota:read",
    approvals: "menu:approvals",
    knowledge: "menu:knowledge",
    apps: "menu:apps",
    flows: "menu:flows",
    workflows: "menu:workflows",
    traces: "menu:traces",
    monitor: "menu:monitor",
    org: "menu:org",
    system: "menu:system",
  };
  const ALL_TABS = [
    { id: "chat", label: "对话", Icon: MessageSquare },
    { id: "mcp", label: "MCP", Icon: LayoutGrid },
    { id: "skills", label: "技能", Icon: Sparkles },
    { id: "agents", label: "Agent", Icon: Bot },
    { id: "evals", label: "评测", Icon: FlaskConical },
    { id: "knowledge", label: "知识库", Icon: BookOpen },
    { id: "apps", label: "应用", Icon: Boxes },
    { id: "flows", label: "编排", Icon: GitBranch },
    { id: "workflows", label: "工作流", Icon: Workflow },
    { id: "usage", label: "用量", Icon: BarChart3 },
    { id: "cost", label: "成本", Icon: Receipt },
    { id: "approvals", label: "审批", Icon: ClipboardCheck },
    { id: "traces", label: "链路", Icon: Activity },
    { id: "monitor", label: "监控", Icon: Bell },
    { id: "org", label: "组织", Icon: Building2 },
    { id: "system", label: "系统", Icon: Shield },
  ] as const;

  // 只显示有权限的菜单；老数据（没有 menu:* 的角色）默认给"对话"，避免登录后一片空白。
  // 一律走 hasPerm：角色里可能是 `menu:*`，直接 includes 会漏掉域级通配，
  // 结果是后端放行、前端没入口——用户以为功能没做。
  const TABS = ALL_TABS.filter(
    (t) => hasPerm(perms, MENU_PERM[t.id]) || (t.id === "chat" && perms.length === 0),
  );

  if (TABS.length > 0 && !TABS.some((t) => t.id === tab)) {
    // 权限变化后当前菜单可能不可见，自动落到第一个可见入口
    setTimeout(() => goTab(TABS[0].id), 0);
  }

  // 首次登录（或被重置口令后）必须改密，否则不让人进主界面
  const mustChange = Boolean(auth?.user?.must_change_password);

  return (
    <div className="flex h-full flex-col">
      <Watermark text={watermarkText} />
      {mustChange && auth && (
        <ChangePasswordModal
          token={auth.token}
          forced
          onDone={(m) => {
            setPwdNotice(m);
            tokenStore.clear();
            setAuth(null);
          }}
        />
      )}
      {/* 顶部导航：对话 / MCP / 技能 */}
      <header className="flex h-12 shrink-0 items-center gap-4 border-b bg-card px-4">
        <div className="flex items-center gap-1.5 text-[13px] font-semibold">
          <Sparkles size={15} className="text-brand" /> 企业 AI 平台
        </div>
        <nav className="flex items-center gap-1">
          {TABS.map(({ id, label, Icon }) => (
            <button
              key={id}
              onClick={() => goTab(id)}
              className={
                tab === id
                  ? "flex items-center gap-1 rounded-full bg-brand px-3 py-1 text-[12px] font-medium text-white"
                  : "flex items-center gap-1 rounded-full px-3 py-1 text-[12px] text-muted-foreground hover:bg-secondary"
              }
            >
              <Icon size={12} /> {label}
            </button>
          ))}
        </nav>
        <div className="ml-auto flex items-center gap-2 text-[12px]">
          {canManageModels && (
            <button
              onClick={() => openLazy(() => setShowSettings(true))}
              className="flex items-center gap-1 rounded-md border px-2 py-1 text-muted-foreground hover:text-foreground"
              title="模型设置（厂商 / API Key / 模型目录）"
            >
              <Settings2 size={13} /> 模型设置
            </button>
          )}
          <button
            onClick={() => openLazy(() => setShowKeys(true))}
            className="flex items-center gap-1 rounded-md border px-2 py-1 text-muted-foreground hover:text-foreground"
            title="我的 API Key：给自己电脑上的 AI 工具使用"
          >
            <KeyRound size={13} /> API Key
          </button>
          <button
            onClick={() => openLazy(() => setShowProfile(true))}
            className="flex items-center gap-1 rounded-md border px-2 py-1 text-muted-foreground hover:text-foreground"
            title="个人信息：姓名 / 部门 / 角色 / 权限 / 因审批获得的授权"
          >
            {auth.user.display_name || auth.user.username}
          </button>
          <button
            onClick={logout}
            className="flex items-center gap-1 rounded-md border px-2 py-1 text-muted-foreground hover:text-foreground"
            title="退出登录"
          >
            <LogOut size={13} />
          </button>
        </div>
      </header>

      <div className="flex min-h-0 flex-1">
        {/* 懒加载边界：所有按需加载的页面都在这棵子树里。
            放错位置（比如放到 <main> 里）会让懒组件没有边界 →
            React 直接抛错并卸载整棵树 → 页面全白。 */}
        <Suspense
          fallback={
            <div className="grid flex-1 place-items-center text-[11.5px] text-muted-foreground">
              正在打开…
            </div>
          }
        >
        {tab === "chat" ? (
          <>
      <SessionSidebar
        sessions={sessions}
        activeId={activeId}
        user={auth.user}
        onNew={newChat}
        onSelect={selectSession}
        onRename={handleRename}
        onDelete={handleDelete}
        onLogout={logout}
      />

      <main className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-12 shrink-0 items-center gap-3 border-b px-4">
          <div className="min-w-0 truncate text-[13px] font-medium">{activeTitle}</div>
          <div className="ml-auto flex items-center gap-2">

            <button
              onClick={() => openLazy(() => setShowModels((v) => !v))}
              className={
                showModels
                  ? "flex items-center gap-1 rounded-md border border-brand/40 bg-brand/10 px-2 py-1 text-[12px] text-brand"
                  : "flex items-center gap-1 rounded-md border px-2 py-1 text-[12px] text-muted-foreground hover:text-foreground"
              }
              title="模型订阅：申请模型使用权（管理员在这里审批）"
            >
              <Plus size={12} /> 模型订阅
              {models.length === 0 && <span className="text-destructive">!</span>}
            </button>
            <button
              onClick={() => setTaskMode((v) => !v)}
              className={
                "flex items-center gap-1 rounded-md border px-2 py-1 text-[12px] " +
                (taskMode ? "border-brand/50 bg-brand/10 text-brand" : "text-muted-foreground hover:text-foreground")
              }
              title="任务模式：多个 Agent 分工协作完成一件事（会消耗更多 token）"
            >
              <GitBranch size={12} /> 任务模式{taskMode ? " 开" : ""}
            </button>
            <select
              value={model}
              onChange={(e) => setModel(e.target.value)}
              className="max-w-[260px] rounded-md border bg-background px-2 py-1 text-[12px] outline-none focus:ring-2 focus:ring-brand/20"
              title="选择模型（按厂商分组）"
            >
              {models.length === 0 && (
                <option value="">{needsSetup ? "未配置模型 → 点「模型设置」添加" : "加载模型…"}</option>
              )}
              {groupByVendor(models).map(([vendor, items]) => (
                <optgroup key={vendor} label={vendor}>
                  {items.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.label}
                      {m.reasoning ? " · 思考" : ""}
                    </option>
                  ))}
                </optgroup>
              ))}
            </select>
          </div>
        </header>

        <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
          <div className="mx-auto max-w-3xl space-y-5 px-4 py-6">
            {messages.length === 0 ? (
              <div className="pt-16 text-center">
                <div className="mx-auto mb-3 grid h-11 w-11 place-items-center rounded-xl border bg-card">
                  <Sparkles size={18} className="text-brand" />
                </div>
                <div className="text-[15px] font-medium">今天想查什么？</div>
                <div className="mt-1 text-[13px] text-muted-foreground">
                  业务事实会通过 MCP 工具查询，不凭记忆回答
                </div>
                <div className="mx-auto mt-6 flex max-w-md flex-col gap-2">
                  {SUGGESTIONS.map((s) => (
                    <button
                      key={s}
                      onClick={() => handleSend(s)}
                      className="rounded-lg border bg-card px-3 py-2.5 text-left text-[13px] transition hover:border-brand/40 hover:text-brand"
                    >
                      {s}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              messages.map((m) => (
                // 每条消息单独设边界：一条渲染失败不影响其他消息与输入框
                <MessageErrorBoundary key={m.key} context={m.traceId || m.key} payload={m}>
                  <MessageBubble msg={m} />
                </MessageErrorBoundary>
              ))
            )}
            <div ref={bottomRef} />
          </div>
        </div>

        <Composer
          disabled={!auth}
          streaming={streaming}
          onSend={handleSend}
          onStop={stop}
          initialText={pendingPrompt}
          onConsumed={() => setPendingPrompt("")}
        />
      </main>
            {showModels && (
              <ModelDrawer
                token={auth.token}
                isAdmin={canManageModels}
                onClose={() => setShowModels(false)}
                onChanged={() => void loadModels(auth.token)}
              />
            )}
          </>
        ) : tab === "mcp" ? (
          <ViewErrorBoundary view="MCP">
            <McpView token={auth.token} isAdmin={canManageModels} />
          </ViewErrorBoundary>
        ) : tab === "agents" ? (
          <ViewErrorBoundary view="Agent">
            <AgentsView token={auth.token} isAdmin={canManageModels} />
          </ViewErrorBoundary>
        ) : tab === "knowledge" ? (
          <ViewErrorBoundary view="知识库">
            <KnowledgeView token={auth.token} />
          </ViewErrorBoundary>
        ) : tab === "apps" ? (
          <ViewErrorBoundary view="应用">
            <AppsView token={auth.token} />
          </ViewErrorBoundary>
        ) : tab === "flows" ? (
          <ViewErrorBoundary view="编排">
            <FlowsView token={auth.token} onOpenTrace={openTrace} />
          </ViewErrorBoundary>
        ) : tab === "workflows" ? (
          <ViewErrorBoundary view="工作流">
            <WorkflowsView token={auth.token} />
          </ViewErrorBoundary>
        ) : tab === "traces" ? (
          <ViewErrorBoundary view="链路">
            <TracesView token={auth.token} isAdmin={canManageModels} focusTrace={focusTrace} />
          </ViewErrorBoundary>
        ) : tab === "monitor" ? (
          <ViewErrorBoundary view="监控">
            <MonitoringView token={auth.token} permissions={perms} onOpenTrace={openTrace} />
          </ViewErrorBoundary>
        ) : tab === "evals" ? (
          <ViewErrorBoundary view="评测">
            <EvalsView token={auth.token} permissions={perms} onOpenTrace={openTrace} />
          </ViewErrorBoundary>
        ) : tab === "org" ? (
          <ViewErrorBoundary view="组织">
            <OrgView token={auth.token} permissions={perms} />
          </ViewErrorBoundary>
        ) : tab === "system" ? (
          <ViewErrorBoundary view="系统">
            <SystemView token={auth.token} meId={auth.user.id} />
          </ViewErrorBoundary>
        ) : tab === "approvals" ? (
          <ViewErrorBoundary view="审批">
            <ApprovalsView token={auth.token} userId={auth.user.id} />
          </ViewErrorBoundary>
        ) : tab === "usage" ? (
          <ViewErrorBoundary view="用量">
            <UsageView token={auth.token} isAdmin={canManageModels} />
          </ViewErrorBoundary>
        ) : tab === "cost" ? (
          <ViewErrorBoundary view="成本">
            <CostBillView token={auth.token} />
          </ViewErrorBoundary>
        ) : (
          <SkillsView
            token={auth.token}
            onUse={(prompt) => {
              setPendingPrompt(prompt);
              goTab("chat");
            }}
          />
        )}
        </Suspense>
      </div>

      {showKeys && <ApiKeysPanel token={auth.token} onClose={() => setShowKeys(false)} />}

      {showSettings && (
        <SettingsPanel
          token={auth.token}
          onClose={() => setShowSettings(false)}
          onChanged={() => void loadModels(auth.token)}
        />
      )}

      {showProfile && (
        <ProfileDialog
          token={auth.token}
          user={auth.user}
          roles={roles}
          permissions={perms}
          onClose={() => setShowProfile(false)}
        />
      )}
    </div>
  );
}
