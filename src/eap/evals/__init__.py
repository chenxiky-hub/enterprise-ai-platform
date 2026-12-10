"""评测门禁（M2）：golden 用例 + eval runner + L1/L2 两级判定。

HLD 质量层的"证明与改进"：改了 Agent 但不知道有没有变差——
发布前强制跑 L1 冒烟用例，不达标不放行；全量 L2 出得分报告做版本回归。

    用例（EvalCase） ──L1──▶ 发布门禁（agents_api.publish_version 前置）
                  └─L2──▶ 全量报告（版本对比 / 回归）
"""

from eap.evals.runner import run_eval, run_gate

__all__ = ["run_eval", "run_gate"]
