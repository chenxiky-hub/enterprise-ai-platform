import { Component, type ErrorInfo, type ReactNode } from "react";
import { AlertCircle, ChevronDown, ChevronRight } from "lucide-react";

/**
 * 消息级错误边界。
 *
 * 为什么必须单独包一层：
 *   一条消息里塞了 markdown、工具卡片、步骤时间线、反馈按钮，
 *   任意一个子组件抛错，React 会把整棵树卸载 → 用户看到"白屏 + 报错了"，
 *   而真正的原因只在控制台里，用户和运维都拿不到。
 *   真机事故（v0.79.2）：ToolCallCard 因为拿不到 args 抛 TypeError，整条消息消失。
 *
 * 设计取舍：
 *   · 只坏这一条消息，其他消息与输入框照常工作（局部隔离，不是全局兜底）
 *   · 默认折叠原始数据，展开可复制——既不让用户被 JSON 淹没，也不隐藏证据
 *   · 不吞异常：componentDidCatch 里 console.error，便于前端日志/监控采集
 */
interface Props {
  children: ReactNode;
  /** 用于排查：消息 id / trace id */
  context?: string;
  /** 出错时可供复制的原始数据 */
  payload?: unknown;
}

interface State {
  error: Error | null;
  open: boolean;
}

export class MessageErrorBoundary extends Component<Props, State> {
  state: State = { error: null, open: false };

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // 不静默：控制台 + 后续可接监控
    console.error("[MessageErrorBoundary] 消息渲染失败", { context: this.props.context, error, info });
  }

  private copy = () => {
    const text = JSON.stringify({ context: this.props.context, error: String(this.state.error), payload: this.props.payload }, null, 2);
    void navigator.clipboard.writeText(text);
  };

  render() {
    const { error, open } = this.state;
    if (!error) return this.props.children;

    return (
      <div className="rounded-md border border-destructive/40 bg-destructive/5 px-3 py-2" data-eap-msg-error="">
        <div className="flex items-start gap-2 text-[12px]">
          <AlertCircle size={14} className="mt-0.5 shrink-0 text-destructive" />
          <div className="min-w-0 flex-1">
            <div className="font-medium text-destructive">这条消息渲染失败了</div>
            <div className="mt-0.5 text-[11px] text-muted-foreground">
              内容本身没有丢，可以展开查看原始数据；其他消息不受影响。
              {this.props.context ? <span className="ml-1 font-mono">{this.props.context}</span> : null}
            </div>
            <div className="mt-1 flex items-center gap-2 text-[11px]">
              <button
                type="button"
                onClick={() => this.setState({ open: !open })}
                className="inline-flex items-center gap-0.5 text-brand hover:underline"
              >
                {open ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
                {open ? "收起错误详情" : "展开错误详情"}
              </button>
              <button type="button" onClick={this.copy} className="text-brand hover:underline">
                复制错误与原始数据
              </button>
            </div>
            {open && (
              <pre className="mt-1 max-h-40 overflow-auto rounded bg-card p-2 font-mono text-[10px] text-muted-foreground">
                {String(error?.stack || error?.message || error)}
              </pre>
            )}
          </div>
        </div>
      </div>
    );
  }
}
