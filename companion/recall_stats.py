#!/usr/bin/env python3
"""被想起次数（2026-11-06，S7b 第②件）。

依据：AMIE 那组实验——**不改记忆内容、不重训，只演化"访问状态"**，
在 5 个宿主 × 3 个基准上 15 次对比全涨。最意外的一条：什么都不学、只累加次数，
在好几个设置里就够用。所以第一版**不做学习策略**。

设计上的两个决定：
1. **独立一张小表** `recall_stats(mid, n, last)`，不碰 `memories`——
   主库每改一次，`memory_search.rows()` 的 mtime 缓存就整库重读（带 embedding JSON），
   加字段会连带触发 FTS 触发器。
2. **权重乘在 RRF 分上，不直接加**：RRF 的分值量级是 1/61≈0.016，
   如果按原方案"加 0.05·log(1+n)"，一条被想起 10 次的记忆会直接压过相关性。
   这里改成 `score * (1 + 0.05·log(1+n))`——**比例加成**，量级无关，也不会滚雪球。

用法：
    python3 recall_stats.py top 10     # 看被想起最多的记忆
    python3 recall_stats.py rebuild    # 按 obs 重建（目前不做，留个口）
"""
from __future__ import annotations

import math
import sqlite3
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "memory.db"

ALPHA = 0.05          # 比例权重：一颗常被想起的记忆最多也就多 5%·log(1+n)


def _conn():
    c = sqlite3.connect(DB, timeout=10)
    c.execute("CREATE TABLE IF NOT EXISTS recall_stats("
              "mid INTEGER PRIMARY KEY, n INTEGER NOT NULL DEFAULT 0,"
              " last TEXT NOT NULL DEFAULT '')")
    return c


def ensure() -> bool:
    """建表。库不在/没权限就返回 False（调用方按"没有次数"走）。"""
    try:
        _conn().close()
        return True
    except Exception:
        return False


MIN_GAP_MIN = 10      # 同一条 10 分钟内只计一次：不然每轮注入会把它刷成"红人"


def bump(ids, gap_min: int = MIN_GAP_MIN) -> int:
    """检索命中就 +1（同一条 10 分钟内只算一次）。返回真的写进去几条。"""
    # 2026-11-13：跑对照实验/评测时别污染真实的"被想起次数"（XH_NO_BUMP=1 关掉）
    import os as _os
    if _os.environ.get("XH_NO_BUMP") == "1":
        return 0
    ids = [int(i) for i in (ids or []) if str(i).strip().isdigit()]
    if not ids:
        return 0
    try:
        c = _conn()
        now_dt = datetime.now()
        now = now_dt.isoformat(timespec="seconds")
        n_ok = 0
        for i in ids:
            row = c.execute("SELECT last FROM recall_stats WHERE mid=?", (i,)).fetchone()
            if row and row[0]:
                try:
                    if (now_dt - datetime.fromisoformat(row[0])).total_seconds() < gap_min * 60:
                        continue
                except Exception:
                    pass
            c.execute("INSERT INTO recall_stats(mid, n, last) VALUES(?, 1, ?) "
                      "ON CONFLICT(mid) DO UPDATE SET n = n + 1, last = excluded.last", (i, now))
            n_ok += 1
        c.commit()
        c.close()
        return n_ok
    except Exception:
        return 0


def counts() -> dict:
    """{mid: n}。表很小（几百行），直接读，不做缓存。"""
    try:
        c = _conn()
        out = {int(r[0]): int(r[1]) for r in c.execute("SELECT mid, n FROM recall_stats")}
        c.close()
        return out
    except Exception:
        return {}


def weight(n: int) -> float:
    """比例加成的系数：0 次 = 1.0，10 次 ≈ 1.12，100 次 ≈ 1.23。"""
    return 1.0 + ALPHA * math.log(1 + max(0, int(n or 0)))


def top(k: int = 10) -> list:
    try:
        c = _conn()
        rows = c.execute(
            "SELECT r.mid, r.n, r.last, substr(m.text, 1, 60) FROM recall_stats r "
            "LEFT JOIN memories m ON m.id = r.mid ORDER BY r.n DESC LIMIT ?", (int(k),)).fetchall()
        c.close()
        return [{"mid": r[0], "n": r[1], "last": r[2], "text": r[3] or "（这条记忆没了）"}
                for r in rows]
    except Exception:
        return []


if __name__ == "__main__":
    import sys
    cmd = (sys.argv[1] if len(sys.argv) > 1 else "top").lower()
    if cmd == "top":
        k = int(sys.argv[2]) if len(sys.argv) > 2 else 10
        rows = top(k)
        if not rows:
            print("还没有被想起过的记忆。")
        for r in rows:
            print("#%-5d %3d 次  %s  %s" % (r["mid"], r["n"], r["last"][:16], r["text"][:40]))
    else:
        print("用法：recall_stats.py top [N]")
