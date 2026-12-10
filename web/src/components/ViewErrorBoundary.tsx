import { Component, type ErrorInfo, type ReactNode } from "react";
import { AlertTriangle, RotateCcw } from "lucide-react";

/**
 * 视图级错误边界。
 *
 * 为什么要第二层（消息级之外）：
 *   消息级边界救不了"整个视图崩"——比如编排画布的一个节点组件抛错、
 *   或某个列表渲染了 undefined.length。这时 React 会卸载整棵树，
 *   用户看到的是白屏 + 导航还在，只能刷新页面，操作上下文全丢。
 *
 * 处理方式：
 *   只坏当前视图，导航与其他页签照常可点（用户能立刻切走）；
 *   提供"重试"（重挂载子树）与"复制错误"（便于报障）。
 */
interface Props {
  children: ReactNode;
  /** 视图名，用于报错定位 */
  view: string;
}

interface State {
  error: Error | null;
  nonce: number;
}

export class ViewErrorBoundary extends Component<Props, State> {
  state: State = { error: null, nonce: 0 };

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error(`[ViewErrorBoundary] 视图 ${this.props.view} 渲染失败`, { error, info });
  }

  private retry = () => this.setState((s) => ({ error: null, nonce: s.nonce + 1 }));

  private copy = () => {
    void navigator.clipboard?.writeText(
      JSON.stringify({ view: this.props.view, error: String(this.state.error?.stack || this.state.error) }, null, 2),
    );
  };

  render() {
    if (!this.state.error) {
      // 外层是横向 flex（App 的 sidebar + 内容区）：这里必须 flex-1 撑满宽度，
      // 否则会被当成普通 flex 子项收缩到内容宽度 → 整个视图挤在左边、右侧大片空白
      return (
        <div key={this.state.nonce} className="h-full min-w-0 flex-1">
          {this.props.children}
        </div>
      );
    }
    return (
      <div className="flex h-full min-w-0 flex-1 items-center justify-center p-6" data-eap-view-error="">
        <div className="max-w-lg rounded-lg border border-destructive/40 bg-destructive/5 p-4">
          <div className="flex items-start gap-2">
            <AlertTriangle size={16} className="mt-0.5 shrink-0 text-destructive" />
            <div>
              <div className="text-[13px] font-semibold text-destructive">这个页面没能打开</div>
              <div className="mt-1 text-[12px] text-muted-foreground">
                页面组件渲染出错，其他页面不受影响。可以先重试；如果一直失败，把错误复制给管理员。
              </div>
              <pre className="mt-2 max-h-32 overflow-auto rounded bg-card p-2 font-mono text-[10px] text-muted-foreground">
                {String(this.state.error?.message || this.state.error)}
              </pre>
              <div className="mt-2 flex items-center gap-2 text-[11px]">
                <button
                  onClick={this.retry}
                  className="inline-flex items-center gap-1 rounded border px-2 py-0.5 hover:border-brand/40 hover:text-brand"
                >
                  <RotateCcw size={11} /> 重试
                </button>
                <button onClick={this.copy} className="text-brand hover:underline">
                  复制错误详情
                </button>
                <span className="text-muted-foreground">视图：{this.props.view}</span>
              </div>
            </div>
          </div>
        </div>
      </div>
    );
  }
}
