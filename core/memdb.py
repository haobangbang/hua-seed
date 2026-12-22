#!/usr/bin/env python3
"""记忆沙箱（2026-11-08，S9 用）。

**为什么要它**：S9 要拿"虚构的项目"测她（记得住、改得过来、不知道不编……）。
那些虚构的东西一旦写进真记忆，她以后就会拿假项目当真事说——之前已经吃过一次
（测试造的《甲书》《花嫁》混进了真账本）。

**怎么用**：
    XH_MEM_SANDBOX=1 python3 app.py chat ...
或在自己脚本最前面 `import memdb; memdb.install()`。

打开后：
- `data/memory.db` 的读写会被转到 `data/memory-sandbox.db`；
- 沙箱库第一次用时按真库的**表结构**建（不带任何真记忆）；
- `HS_DB` 也一并指过去，这样子进程（比如 `app.py remember`）跟着走。

**不碰的东西**：真库文件本身一个字节都不动；日记/天记/台账照常（它们不是"记忆"）。
"""
from __future__ import annotations

import os
import shutil
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REAL = ROOT / "data" / "memory.db"
SANDBOX = ROOT / "data" / "memory-sandbox.db"


def on() -> bool:
    return str(os.environ.get("XH_MEM_SANDBOX") or "").strip() in ("1", "true", "yes")


def path() -> Path:
    """当前该用哪个记忆库。"""
    p = os.environ.get("HS_DB")
    if p:
        return Path(p)
    return SANDBOX if on() else REAL


def ensure() -> Path:
    """沙箱库不存在就建一个：**复制真库的表结构（含 FTS 与触发器），再把记忆清空**。

    2026-11-08 第一版想"照着 sqlite_master 里的 SQL 一条条建"，结果 FTS 的影子表
    （memories_fts_data 之类）不能手工建，触发器跟着失败——写进去直接报错。
    改成"整库拷一份再清空数据"，表结构和搜索引擎都跟真库一模一样。
    """
    p = path()
    if p.exists() and p.stat().st_size > 0:
        return p
    p.parent.mkdir(parents=True, exist_ok=True)
    if REAL.exists():
        shutil.copyfile(REAL, p)
        c = sqlite3.connect(str(p))
        try:
            for t in ("memories", "memories_archived", "profile", "conflicts", "recall_stats"):
                try:
                    c.execute("DELETE FROM %s" % t)
                except Exception:
                    pass
            c.commit()
            try:
                c.execute("VACUUM")
            except Exception:
                pass
        finally:
            c.close()
        return p
    c = sqlite3.connect(str(p)); c.close()
    return p


def install() -> Path:
    """装好沙箱：设 HS_DB + 把 sqlite3.connect 里指向真库的转到沙箱。"""
    if not on():
        return REAL
    sb = ensure()
    os.environ["HS_DB"] = str(sb)
    real_s = str(REAL)
    sb_s = str(sb)
    if getattr(sqlite3, "_xh_sandbox_patched", False):
        return sb
    _real_connect = sqlite3.connect

    def _connect(database, *a, **k):
        try:
            d = str(database)
            # 2026-11-08：相对路径也要认（我第一版只认绝对路径，结果"data/memory.db"
            # 这种写法绕过去了，测试条目直接进了真库——当场发现并清掉）。
            if d == real_s or d.endswith("/data/memory.db") or d == "data/memory.db" \
                    or os.path.abspath(d) == real_s:
                database = sb_s
        except Exception:
            pass
        return _real_connect(database, *a, **k)

    sqlite3.connect = _connect
    sqlite3._xh_sandbox_patched = True
    return sb


if __name__ == "__main__":
    print("沙箱开关:", on())
    print("现在用:", path())
    print("已存在:", path().exists())
