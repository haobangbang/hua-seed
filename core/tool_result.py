#!/usr/bin/env python3
"""Unified structured tool result contract.

Produces a single authoritative receipt at the commit point of each tool call:
logs, conversation trace, fact-checking, and model-facing display text all derive
from this object rather than re-parsing truncated display strings.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional

VALID_OUTCOMES = frozenset({"ok", "denied", "invalid_args", "failed", "unknown"})


@dataclass(frozen=True)
class ToolResult:
    """Structured outcome of a single tool invocation."""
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
            raise ValueError(f"Invalid outcome: {self.outcome!r}; allowed: {sorted(VALID_OUTCOMES)}")

    def to_trace_fields(self) -> Dict[str, Any]:
        """Export structured fields to merge into a trace record."""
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
