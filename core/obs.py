#!/usr/bin/env python3
"""obs.py —— 一条动作，一条最终结果（S2）。

为什么要有它（2026-10-29）：
以前"做完了没有"只写在各自的日志里，而且字段各写各的——`autonomy.jsonl` 的
`action` 是"想做什么"、`did` 才是"做成了什么"，混着统计就出错（那次 7 次写本子 vs 6 条记录）。
外审的判词是：**不要再把"日志里有一行"当成"事情成功完成"。**

这层的规矩：
1. **一个动作只有一条最终结果**。重试不是结果状态——终态只有 completed / skipped / failed / unknown，
   重试记成 `attempt_id` 递增的另一条，统计时按 `action_id` 去重。
2. **业务状态和记录状态分开**：`business_status`（事情成没成）+ `observation_status`
   （我们有没有能力确认它的结果，比如读回文件、拿到退出码）。
   业务成功但无法确认结果 ≠ 业务失败。
3. **多进程写同一份文件，靠同一个稳定锁文件串行**（`fcntl.flock`）。不是"模块级锁"——
   那只能管同一个进程里的线程。
4. **写日志失败不能再抛**，也不能为了补日志重做业务：写失败就落到 `data/obs_failures.log` 并打 stderr。

用法：
    import obs
    obs.record("action_result", action_id="a1", trigger="autonomous", origin="self_selected",
               business_status="completed", action="read", source_ids=["book:x#12"])
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
LOG = DATA / "obs.jsonl"
LOCK = DATA / "obs.lock"
FAIL = DATA / "obs_failures.log"
ROTATE_BYTES = 5 * 1024 * 1024
SCHEMA_VERSION = 1
POLICY_VERSION = os.environ.get("XH_POLICY", "2026-10-29.S2")
CST = timezone(timedelta(hours=8))

TERMINAL = ("completed", "skipped", "failed", "unknown")


def now_iso() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def new_action_id() -> str:
    return uuid.uuid4().hex[:12]


def _rotate_if_needed() -> None:
    """轮转也在同一把锁里做，避免"一边写一边改名"。"""
    try:
        if LOG.exists() and LOG.stat().st_size > ROTATE_BYTES:
            stamp = datetime.now(CST).strftime("%Y%m%d-%H%M%S")
            LOG.replace(DATA / ("obs-%s.jsonl" % stamp))
    except Exception:
        pass


def record(kind: str, *, action_id: str, trigger: str, origin: str = "",
           business_status: str, action: str = "", attempt_id: str = "1",
           parent_event_id: str = "", observation_status: str = "ok",
           source_ids=None, artifact_ids=None, extra=None, experiment_id: str = "") -> bool:
    """写一条最终结果。返回 True/False（写没写成功），**绝不抛异常**。

    business_status 只接受 completed / skipped / failed / unknown 四种终态；
    给别的值一律记成 unknown 并留一条 note —— 宁可说"不知道"，也不假装成功。
    """
    # 2026-11-04：测试里造的书（《甲书》《花嫁》试读）被写进了**真账本**——
    # `tests/test_read_book_switch.py` 把 reading 的书单换成假的，却没换 obs 的落点，
    # 于是账本里多了 49 条她"读过"假书。测试要设 `XH_NO_OBS=1` 或自己指到临时目录。
    # 用单独的环境变量、不复用 XH_SANDBOX：沙箱会让 read_book 直接短路，换书测试就跑不了了。
    import os as _os_obs
    if _os_obs.environ.get("XH_NO_OBS") == "1":
        return True
    if business_status not in TERMINAL:
        extra = dict(extra or {})
        extra.setdefault("bad_status", str(business_status))
        business_status = "unknown"

    row = {
        "schema_version": SCHEMA_VERSION,
        "event_id": uuid.uuid4().hex[:12],
        "action_id": action_id or new_action_id(),
        "attempt_id": str(attempt_id),
        "parent_event_id": parent_event_id or "",
        "kind": kind,
        "trigger": trigger or "unknown",
        "origin": origin or "",
        "action": action,
        "business_status": business_status,
        "observation_status": observation_status or "ok",
        "source_ids": list(source_ids or []),
        "artifact_ids": list(artifact_ids or []),
        "policy_version": POLICY_VERSION,
        "experiment_id": experiment_id or os.environ.get("XH_EXP", ""),
        "ts": now_iso(),
    }
    if extra:
        row["extra"] = extra
    line = json.dumps(row, ensure_ascii=False)

    DATA.mkdir(parents=True, exist_ok=True)
    try:
        with open(LOCK, "a") as lk:
            try:
                import fcntl
                fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            except Exception:
                pass
            try:
                _rotate_if_needed()
                with LOG.open("a", encoding="utf-8") as f:
                    f.write(line + "\n")
                    f.flush()
                    os.fsync(f.fileno())
            finally:
                try:
                    import fcntl
                    fcntl.flock(lk.fileno(), fcntl.LOCK_UN)
                except Exception:
                    pass
        return True
    except Exception as e:  # noqa: BLE001
        # 记不下来也不能重做业务；留一条独立痕迹，让人看得见"这次没记成"
        try:
            with FAIL.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": now_iso(), "error": str(e)[:120], "row": row},
                                   ensure_ascii=False) + "\n")
        except Exception:
            pass
        print("[obs] 记录写失败：%s" % str(e)[:80], file=sys.stderr)
        return False


if __name__ == "__main__":
    ok = record("action_result", action_id=new_action_id(), trigger="manual",
                origin="test", business_status="completed", action="selftest")
    print("写成功:" if ok else "写失败:", LOG)
