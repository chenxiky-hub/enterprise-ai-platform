import { Component, type ErrorInfo, type ReactNode } from "react";

/**
 * 渲染异常兜底。
 *
 * 为什么必须有：React 18 里，组件渲染抛错且没有 ErrorBoundary 时，
 * **整棵树会被卸载** —— 用户看到的是纯白页面，控制台里才有原因。
 * 今天连续两次"点菜单全白"（Suspense 位置错、懒加载分块 404）都是这个形态，
 * 而且都被误判成"后端挂了"。
 *
 * 有兜底之后：错误、堆栈首行、可复制的诊断信息，以及一条明确的下一步。
 */

type State = { error: Error | null; info: string };

export class ErrorBoundary extends Component<{ children: ReactNode }, State> {
  state: State = { error: null, info: "" };

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // 控制台保留完整堆栈，页面上只放能看懂的
    console.error("[render-error]", error, info.componentStack);
    this.setState({ info: (info.componentStack ?? "").split("\n").slice(0, 4).join("\n") });
  }

  render() {
    const { error, info } = this.state;
    if (!error) return this.props.children;

    const msg = String(error?.message ?? error);
    const staleChunk = /Failed to fetch dynamically imported module|dynamically imported|Loading chunk/i.test(msg);

    return (
      <div className="grid h-full place-items-center px-6">
        <div className="w-full max-w-md rounded-xl border bg-card p-5 text-[12.5px] leading-relaxed">
          <div className="mb-1 text-[13px] font-semibold">
            {staleChunk ? "页面已更新，需要刷新一次" : "这个页面出错了"}
          </div>
          <div className="mb-3 text-muted-foreground">
            {staleChunk
              ? "你打开的页面比服务器上的版本旧（发布后文件名变了），刷新即可恢复。"
              : "界面渲染时出现异常，其它页面一般不受影响。下面的信息可以直接复制给维护者。"}
          </div>

          <pre className="mb-3 max-h-28 overflow-auto rounded bg-secondary/60 p-2 font-mono text-[10.5px] text-muted-foreground">
            {msg}
            {info ? "\n" + info : ""}
          </pre>

          <div className="flex gap-2">
            <button
              onClick={() => window.location.reload()}
              className="rounded-md bg-primary px-3 py-1.5 text-[12px] font-medium text-primary-foreground hover:opacity-90"
            >
              {staleChunk ? "刷新页面" : "重新加载"}
            </button>
            <button
              onClick={() => this.setState({ error: null, info: "" })}
              className="rounded-md border px-3 py-1.5 text-[12px] text-muted-foreground hover:text-foreground"
            >
              返回继续
            </button>
          </div>
        </div>
      </div>
    );
  }
}
