#!/usr/bin/env python3
"""claimcheck.py -- Audit trail for edit/lookup claims against actual tool traces.

Logs claims without blocking speech so you can track grounded vs. ungrounded claims daily.
Supports both English and Chinese claim phrasing.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "data" / "claims.jsonl"

CODE_CLAIM = re.compile(
    r"(改好了|改完了|修好了|修复好了|写好了|写好|弄好了|保存好了|已改|已修复|已经改好"
    r"|\b(?:fixed|saved|updated|written to file|applied the edit)\b)",
    re.I,
)
LOOKUP_CLAIM = re.compile(
    r"(查过了|我查了|查了记忆|翻了日记|翻过日记|记忆里说|之前查过|按编号查"
    r"|\b(?:checked the logs|checked memory|looked it up|read the file)\b)",
    re.I,
)

CODE_TOOLS = ("propose_edit", "apply_edit")
LOOKUP_TOOLS = ("recall", "search_memory", "read_file", "read_book", "grep", "glob", "read_doc")

BAD_PREFIX = (
    "[Restricted]", "（运行模式限制）", "out of bounds", "missing argument",
    "unknown argument", "tool error", "failed", "blocked",
    "越界了", "缺参数", "不认识的参数", "工具出错了", "没这个待批改动", "失败", "抓不下来", "这条命令被拦下了",
)


def _ok(trace_item: dict) -> bool:
    st = trace_item.get("status")
    if st is not None:
        return st == "ok"
    r = str(trace_item.get("result") or "").lstrip()
    low = r.lower()
    return not any(low.startswith(b.lower()) for b in BAD_PREFIX)


def kinds(text: str) -> list:
    out = []
    s = str(text or "")
    if CODE_CLAIM.search(s):
        out.append("edit_claim")
    if LOOKUP_CLAIM.search(s):
        out.append("lookup_claim")
    return out


def evidence(kind: str, trace) -> list:
    names = CODE_TOOLS if kind == "edit_claim" else LOOKUP_TOOLS
    return [str(t.get("name")) for t in (trace or []) if str(t.get("name")) in names and _ok(t)]


def note(q: str, answer: str, trace) -> dict:
    """Record a claim audit entry (no-op if no claim is present)."""
    ks = kinds(answer)
    if not ks:
        return {}
    rows = []
    for kind in ks:
        ev = evidence(kind, trace)
        rows.append({
            "ts": datetime.now().isoformat(timespec="seconds"),
            "kind": kind,
            "has_evidence": bool(ev),
            "evidence": ev,
            "ask": str(q or "")[:120],
            "answer": str(answer or "")[:200],
        })
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    except Exception as e:
        try:
            import sys as _sys
            print("[claimcheck] failed to write claim log (%s)" % str(e)[:80], file=_sys.stderr, flush=True)
        except Exception:
            pass
    return rows[0] if rows else {}


def stats(day: str = "") -> dict:
    day = day or datetime.now().strftime("%Y-%m-%d")
    out = {"day": day, "total": 0, "ok": 0, "no": 0, "by_kind": {}, "no_list": []}
    if not LOG.exists():
        return out
    for line in LOG.read_text("utf-8").splitlines():
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        if not str(d.get("ts", "")).startswith(day):
            continue
        out["total"] += 1
        k = d.get("kind") or "?"
        b = out["by_kind"].setdefault(k, {"total": 0, "no": 0})
        b["total"] += 1
        if d.get("has_evidence"):
            out["ok"] += 1
        else:
            out["no"] += 1
            b["no"] += 1
            if len(out["no_list"]) < 5:
                out["no_list"].append(str(d.get("answer") or "")[:60])
    return out


if __name__ == "__main__":
    s = stats()
    print("Claim audit (%s): total=%d, grounded=%d, ungrounded=%d" % (s["day"], s["total"], s["ok"], s["no"]))
    for k, v in s["by_kind"].items():
        print("  %s: %d (ungrounded=%d)" % (k, v["total"], v["no"]))
    for line in s["no_list"]:
        print("  ungrounded example:", line)
