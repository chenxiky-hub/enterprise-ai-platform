"""工具参数校验：JSON Schema + fail-closed。

为什么网关还要再校验一遍（下游 Server 也校验）：
  1. 下游可能是第三方 MCP Server，校验强度不可控；
  2. 模型生成的参数是最不可信输入，必须在**进入网络之前**拦住；
  3. 统一错误信息（指出具体字段路径），便于前端与模型自我修正。
"""

from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator

from eap.errors import ContractViolation


def validate_arguments(schema: dict[str, Any] | None, arguments: dict[str, Any], tool_name: str) -> None:
    """校验不通过抛 ContractViolation（HTTP 400），details 里给出字段路径与原因。"""
    if not schema:
        return

    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(arguments), key=lambda e: [str(p) for p in e.absolute_path])
    if not errors:
        return

    first = errors[0]
    path = ".".join(str(p) for p in first.absolute_path) or "(根)"
    raise ContractViolation(
        f"参数校验失败（{tool_name}.{path}）：{first.message}",
        details={
            "tool": tool_name,
            "path": path,
            "reason": first.message,
            "violations": [
                {
                    "path": ".".join(str(p) for p in e.absolute_path) or "(根)",
                    "reason": e.message,
                }
                for e in errors[:5]
            ],
        },
    )
