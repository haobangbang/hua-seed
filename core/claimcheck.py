#!/usr/bin/env python3
"""claimcheck.py —— 她说"改好了/查过了"的时候，那之前有没有真凭据（S6）。

只记录，不改她的回话、不拦她。每天看一眼有多少条声明没有凭据。

两类声明：
    改好了类   改好了 / 修好了 / 写好了 / 弄好了 / 保存好了 / 已经改 / 已修复 …
    查过了类   查过了 / 我查了 / 翻了日记 / 按记忆里说的 / 之前查过 …

凭据只看**这一轮她真的调过的工具**（`trace`）：改文件要有 propose_edit/apply_edit，
查旧账要有 recall/search_memory/read_file 之类，而且结果不是被拒、不是错。

为什么只记录不拦：拦"说话"会把她逼成少说话；记录 + 每日对账，才看得出趋势。
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "data" / "claims.jsonl"

CODE_CLAIM = re.compile(r"(改好了|改完了|修好了|修复好了|写好了|写好|弄好了|保存好了|已改|已修复|已经改好)")
LOOKUP_CLAIM = re.compile(r"(查过了|我查了|查了记忆|翻了日记|翻过日记|记忆里说|之前查过|按编号查)")

CODE_TOOLS = ("propose_edit", "apply_edit")
LOOKUP_TOOLS = ("recall", "search_memory", "read_file", "read_book", "grep", "glob", "read_doc")

# 只认"开头就是拒绝/失败"的：以前用"包含"，结果记忆正文里出现"失败"两个字，
# 一次正常的 recall 会被判成没凭据（假警报和漏报一样坏）。
BAD_PREFIX = ("（运行模式限制）", "越界了", "缺参数", "不认识的参数", "工具出错了",
              "没这个待批改动", "失败", "抓不下来", "这条命令被拦下了")


def _ok(trace_item: dict) -> bool:
    r = str(trace_item.get("result") or "").lstrip()
    return not any(r.startswith(b) for b in BAD_PREFIX)


def kinds(text: str) -> list:
    out = []
    s = str(text or "")
    if CODE_CLAIM.search(s):
        out.append("改好了类")
    if LOOKUP_CLAIM.search(s):
        out.append("查过了类")
    return out


def evidence(kind: str, trace) -> list:
    names = CODE_TOOLS if kind == "改好了类" else LOOKUP_TOOLS
    return [str(t.get("name")) for t in (trace or [])
            if str(t.get("name")) in names and _ok(t)]


def note(q: str, answer: str, trace) -> dict:
    """记一条（没有声明就什么都不写）。返回记录，方便测试。"""
    ks = kinds(answer)
    if not ks:
        return {}
    rows = []
    for kind in ks:
        ev = evidence(kind, trace)
        rows.append({"ts": datetime.now().isoformat(timespec="seconds"),
                     "kind": kind,
                     "has_evidence": bool(ev),
                     "evidence": ev,
                     "ask": str(q or "")[:120],
                     "answer": str(answer or "")[:200]})
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    except Exception as e:
        # 2026-10-30 审计：声明账写不进 = 对账少算，要吭声。
        try:
            import sys as _sys
            print("[claimcheck] 声明没写进去（%s）" % str(e)[:80], file=_sys.stderr, flush=True)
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
    print("声明对账（%s）：共 %d 条，有凭据 %d，没凭据 %d"
          % (s["day"], s["total"], s["ok"], s["no"]))
    for k, v in s["by_kind"].items():
        print("  %s：%d 条（没凭据 %d）" % (k, v["total"], v["no"]))
    for line in s["no_list"]:
        print("  没有凭据的例子：", line)
