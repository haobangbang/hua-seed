#!/usr/bin/env python3
"""统一工具结构化结果契约。

让业务执行器在可靠提交点生产唯一一份结构化结果：
日志（tools.jsonl）、对话 trace、核对（factcheck）以及给模型的展示文字全部从它派生，
不再对同一次调用反复用展示文本猜测状态。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional

VALID_OUTCOMES = frozenset({"ok", "denied", "invalid_args", "failed", "unknown"})


@dataclass(frozen=True)
class ToolResult:
    """单次工具调用的结构化结果。"""
    tool: str
    operation: str
    outcome: str
    display: str
    effect: str = ""
    target_id: Optional[int] = None
    facts: Dict[str, Any] = field(default_factory=dict)
    reason_code: str = ""

    def __post_init__(self):
        if self.outcome not in VALID_OUTCOMES:
            raise ValueError(f"非法 outcome: {self.outcome!r}，只允许 {sorted(VALID_OUTCOMES)}")

    def to_trace_fields(self) -> Dict[str, Any]:
        """导出可合入 trace 条目的结构化字段。"""
        out: Dict[str, Any] = {
            "status": self.outcome,
            "operation": self.operation,
            "effect": self.effect,
        }
        if self.target_id is not None:
            out["target_id"] = self.target_id
        if self.facts:
            out["facts"] = dict(self.facts)
        if self.reason_code:
            out["reason_code"] = self.reason_code
        return out
