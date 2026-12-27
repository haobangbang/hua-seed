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
import sqlite3
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REAL = ROOT / "data" / "memory.db"
SANDBOX = ROOT / "data" / "memory-sandbox.db"
CLEAR_TABLES = ("memories", "memories_archived", "profile", "conflicts", "recall_stats")
_RAW_CONNECT = sqlite3.connect
_ENSURE_THREAD_LOCK = threading.Lock()


def on() -> bool:
    return str(os.environ.get("XH_MEM_SANDBOX") or "").strip() in ("1", "true", "yes")


def path() -> Path:
    """当前该用哪个记忆库。"""
    p = os.environ.get("HS_DB")
    if p:
        return Path(p)
    return SANDBOX if on() else REAL


def _cleanup_sqlite_files(p: Path, *, include_main: bool = True) -> None:
    suffixes = ("", "-wal", "-shm") if include_main else ("-wal", "-shm")
    for suffix in suffixes:
        cand = Path(str(p) + suffix)
        if cand.exists():
            try:
                cand.unlink()
            except OSError:
                pass


def _backup_and_clear(src_path: Path, dst_tmp: Path) -> None:
    """用 SQLite Backup API 一致复制主库到临时路径，清空目标表并逐表验空。"""
    src_uri = src_path.resolve().as_uri() + "?mode=ro"
    src = _RAW_CONNECT(src_uri, uri=True)
    dst = None
    try:
        dst = _RAW_CONNECT(str(dst_tmp))
        src.backup(dst)
        existing = {
            r[0] for r in dst.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        for t in CLEAR_TABLES:
            if t in existing:
                dst.execute(f"DELETE FROM {t}")
        dst.commit()
        # 逐表硬校验清表结果：任何残留即报错，绝不发布未清空副本
        for t in CLEAR_TABLES:
            if t in existing:
                cnt = int(dst.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
                if cnt != 0:
                    raise RuntimeError(f"沙箱清表校验失败：表 {t} 仍有 {cnt} 条残留记录")
        dst.execute("VACUUM")
    finally:
        try:
            if dst is not None:
                dst.close()
        finally:
            src.close()


def ensure() -> Path:
    """沙箱库不存在就建一个：持锁串行化 + Backup API 复制结构 → 临时路径清空验空 → 原子发布。

    任何复制或清表失败均清理临时文件并显式抛错，绝不发布未清空的真实记忆副本。
    """
    p = path()
    if p.exists() and p.stat().st_size > 0:
        return p
    p.parent.mkdir(parents=True, exist_ok=True)
    from core import state_io as _sio
    with _ENSURE_THREAD_LOCK:
        with _sio.file_lock(p):
            if p.exists() and p.stat().st_size > 0:
                return p
            tmp = p.with_name(f".{p.name}.tmp.{os.getpid()}.{threading.get_ident()}")
            _cleanup_sqlite_files(tmp, include_main=True)
            try:
                if REAL.exists():
                    _backup_and_clear(REAL, tmp)
                else:
                    c = _RAW_CONNECT(str(tmp))
                    c.close()
                _cleanup_sqlite_files(p, include_main=False)
                os.replace(tmp, p)
                _cleanup_sqlite_files(tmp, include_main=False)
                return p
            except Exception:
                _cleanup_sqlite_files(tmp, include_main=True)
                raise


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
