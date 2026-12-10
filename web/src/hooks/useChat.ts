import { useCallback, useRef, useState } from "react";
import { streamChat, streamTask } from "../api/client";
import type { ChatEvent, ChatMessage, TaskStep } from "../api/types";

let seq = 0;
const nextKey = () => `m${Date.now()}_${seq++}`;

export function useChat() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [streaming, setStreaming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const reset = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setMessages([]);
    setStreaming(false);
    setError(null);
    setSessionId(null);
  }, []);

  const stop = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setStreaming(false);
    setMessages((prev) => prev.map((m) => (m.streaming ? { ...m, streaming: false } : m)));
  }, []);

  const send = useCallback(
    async (token: string, text: string, sessionId: string | null, model: string | null) => {
      const nowIso = new Date().toISOString();
      const userMsg: ChatMessage = {
        key: nextKey(),
        role: "user",
        content: text,
        createdAt: nowIso,
        reasoning: "",
        reasoningCount: 0,
        tools: [],
        streaming: false,
      };
      const assistantKey = nextKey();
      const assistantMsg: ChatMessage = {
        key: assistantKey,
        role: "assistant",
        content: "",
        createdAt: nowIso,
        reasoning: "",
        reasoningCount: 0,
        tools: [],
        streaming: true,
      };
      setMessages((prev) => [...prev, userMsg, assistantMsg]);
      setStreaming(true);
      setError(null);

      const controller = new AbortController();
      abortRef.current = controller;

      const patch = (fn: (m: ChatMessage) => ChatMessage) =>
        setMessages((prev) => prev.map((m) => (m.key === assistantKey ? fn(m) : m)));

      try {
        for await (const ev of streamChat(
          token,
          { message: text, session_id: sessionId, model },
          controller.signal,
        )) {
          if (ev.seq === 1) setSessionId(ev.session_id);
          apply(ev, patch);
        }
      } catch (e) {
        const aborted = (e as Error).name === "AbortError";
        const msg = aborted ? "已停止生成" : (e as Error).message;
        if (!aborted) setError(msg);
        patch((m) => ({ ...m, streaming: false, error: msg }));
      } finally {
        patch((m) => ({ ...m, streaming: false }));
        setStreaming(false);
        abortRef.current = null;
      }
    },
    [],
  );


  const sendTask = useCallback(
    async (token: string, task: string, sessionId: string | null, model: string | null) => {
      const userMsg: ChatMessage = {
        key: nextKey(), role: "user", content: task, reasoning: "", reasoningCount: 0, tools: [], streaming: false,
      };
      const assistantKey = nextKey();
      const assistantMsg: ChatMessage = {
        key: assistantKey, role: "assistant", content: "", reasoning: "", reasoningCount: 0,
        tools: [], steps: [], streaming: true,
      };
      setMessages((prev) => [...prev, userMsg, assistantMsg]);
      setStreaming(true);
      setError(null);

      const controller = new AbortController();
      abortRef.current = controller;
      const patch = (fn: (m: ChatMessage) => ChatMessage) =>
        setMessages((prev) => prev.map((m) => (m.key === assistantKey ? fn(m) : m)));

      try {
        for await (const ev of streamTask(
          token,
          { task, session_id: sessionId, model },
          controller.signal,
        )) {
          if (ev.seq === 1) setSessionId(ev.session_id);
          apply(ev, patch);
        }
      } catch (e) {
        const aborted = (e as Error).name === "AbortError";
        const msg = aborted ? "已停止" : (e as Error).message;
        if (!aborted) setError(msg);
        patch((m) => ({ ...m, streaming: false, error: msg }));
      } finally {
        patch((m) => ({ ...m, streaming: false }));
        setStreaming(false);
        abortRef.current = null;
      }
    },
    [],
  );

  return { messages, streaming, error, sessionId, send, sendTask, stop, reset, setMessages };
}

function apply(ev: ChatEvent, patch: (fn: (m: ChatMessage) => ChatMessage) => void) {
  // 链路 ID 随每个事件下发；一拿到就落到消息上，用户随时能复制
  if (ev.trace_id) patch((m) => (m.traceId === ev.trace_id ? m : { ...m, traceId: ev.trace_id }));
  switch (ev.type) {
    case "message_start":
      patch((m) => ({ ...m, provider: ev.provider, vendor: ev.vendor, modelName: ev.model_name }));
      break;
    case "reasoning_delta":
      patch((m) => ({ ...m, reasoning: m.reasoning + ev.text, reasoningCount: ev.index }));
      break;
    case "text_delta":
      patch((m) => ({ ...m, content: m.content + ev.text }));
      break;
    case "degraded":
      // 降级通知：不进入正文（正文只放模型输出），只打标，由气泡渲染角标
      patch((m) => ({ ...m, degraded: true, degradedNote: ev.message }));
      break;
    case "tool_call":
      // 任务模式历史版本发的是 arguments，这里两种都认，避免渲染层拿到 undefined
      patch((m) => ({
        ...m,
        tools: [...m.tools, { tool: ev.tool, args: ev.args ?? ev.arguments ?? {}, status: "running" }],
      }));
      break;
    case "tool_result":
      patch((m) => ({
        ...m,
        tools: m.tools.map((t) =>
          t.tool === ev.tool
            ? {
                ...t,
                status: ev.ok ? "ok" : "error",
                data: ev.data,
                elapsedMs: ev.elapsed_ms,
                cached: Boolean((ev as { cached?: boolean }).cached),
              }
            : t,
        ),
      }));
      break;
    case "run_start":
      patch((m) => ({ ...m, steps: [] }));
      break;
    case "step_start":
      patch((m) => ({
        ...m,
        steps: [
          ...(m.steps ?? []),
          { agent: ev.agent, kind: ev.kind as TaskStep["kind"], title: ev.title, status: "running" },
        ],
      }));
      break;
    case "step_end":
      patch((m) => {
        const steps = [...(m.steps ?? [])];
        const i = steps.findIndex((s) => s.agent === ev.agent && s.status === "running");
        const done: TaskStep = {
          agent: ev.agent,
          kind: ev.kind as TaskStep["kind"],
          title: ev.title,
          status: ev.status as TaskStep["status"],
          summary: ev.summary,
          tokens: ev.tokens,
          latencyMs: ev.latency_ms,
        };
        if (i >= 0) steps[i] = done;
        else steps.push(done);
        return { ...m, steps };
      });
      break;
    case "run_end":
      patch((m) => ({ ...m, streaming: false }));
      break;
    case "done":
      patch((m) => ({ ...m, content: ev.message || m.content, streaming: false }));
      break;
    case "error":
      patch((m) => ({ ...m, streaming: false, error: ev.message }));
      break;
    default:
      break;
  }
}
