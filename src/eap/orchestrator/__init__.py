"""多 Agent 编排层（架构第 3 层）。

与单 Agent 对话的区别：这里回答的不是"这句话怎么回"，而是"这件事怎么做完"——
先拆解，再分派给不同角色，最后复核并汇总。每次执行落 runs + run_steps 可回放。
"""

from eap.orchestrator.service import Orchestrator

__all__ = ["Orchestrator"]
