import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary";
import "./index.css";

// 发版后，旧页面里的懒加载分块会 404（文件名带哈希，重建即失效）。
// 这时不该让用户"点哪都打不开"，而是自动刷新一次拿到新构建。
const CHUNK_ERR =
  /Failed to fetch dynamically imported module|Importing a module script failed|Loading chunk \d+ failed/i;
let reloading = false;

function recoverFromStaleChunk(reason: unknown) {
  const msg = String((reason as Error)?.message ?? reason ?? "");
  if (!CHUNK_ERR.test(msg) || reloading) return false;
  reloading = true;
  const key = "eap.chunkReloadAt";
  const last = Number(sessionStorage.getItem(key) ?? 0);
  // 10 秒内只自动刷一次，避免"刷新→仍失败→再刷新"的死循环
  if (Date.now() - last > 10_000) {
    sessionStorage.setItem(key, String(Date.now()));
    window.location.reload();
  }
  return true;
}

window.addEventListener("unhandledrejection", (e) => {
  if (recoverFromStaleChunk(e.reason)) e.preventDefault();
});
window.addEventListener("error", (e) => {
  recoverFromStaleChunk((e as ErrorEvent).message);
});

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    {/* 任何渲染异常都落到兜底页，而不是把整棵树卸载成白屏 */}
    <ErrorBoundary>
      <App />
    </ErrorBoundary>
  </React.StrictMode>,
);
