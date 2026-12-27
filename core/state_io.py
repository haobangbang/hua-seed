#!/usr/bin/env python3
"""hua-seed（花种） · 并发安全的状态读写与 SQLite WAL 工具。

为什么需要它：
- 多进程（dashboard / pulse / guardian / autonomy 等）会同时读写 data/ 下的 JSON 状态文件；
  直接 write_text 可能写出一半的残文件，先读后写也会丢失并发更新。
- 多个进程同时连接同一个 SQLite 库，默认 DELETE 日志模式和 5 秒以下锁等待容易触发 database is locked。

本模块只依赖 Python 标准库，兼容 Python 3.9+。
"""
import fcntl
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, Union


@contextmanager
def file_lock(path: Union[str, Path]) -> Iterator[None]:
    """基于独立 .lock 文件的跨进程排他锁。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    lock_path = p.with_name(p.name + ".lock")
    f = lock_path.open("a+", encoding="utf-8")
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        finally:
            f.close()


def atomic_write_text(path: Union[str, Path], text: str, encoding: str = "utf-8") -> None:
    """原子写文本：写入进程/线程隔离的临时文件后再 os.replace。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    try:
        with tmp.open("w", encoding=encoding) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def atomic_write_json(path: Union[str, Path], data: Any, indent: Optional[int] = 1) -> None:
    """原子写 JSON 文件。"""
    text = json.dumps(data, ensure_ascii=False, indent=indent)
    atomic_write_text(path, text)


def load_json(path: Union[str, Path], default: Any) -> Any:
    """安全读取 JSON；不存在或损坏时返回 default 的深拷贝或浅拷贝。"""
    p = Path(path)
    try:
        return json.loads(p.read_text("utf-8"))
    except Exception:
        if isinstance(default, dict):
            return dict(default)
        if isinstance(default, list):
            return list(default)
        return default


def locked_update_json(
    path: Union[str, Path],
    updater: Callable[[Any], Any],
    default: Any,
    indent: Optional[int] = 1,
) -> Any:
    """在跨进程文件锁内完成「读取 -> 更新 -> 原子写回」，防止并发覆盖。"""
    p = Path(path)
    with file_lock(p):
        cur = load_json(p, default)
        nxt = updater(cur)
        if nxt is None:
            nxt = cur
        atomic_write_json(p, nxt, indent=indent)
        return nxt


def _is_memory_db(conn: sqlite3.Connection) -> bool:
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        for row in rows:
            if row[1] == "main":
                return not bool(row[2])
    except Exception:
        pass
    return False


def enable_wal(conn: sqlite3.Connection, timeout_ms: int = 5000, strict: bool = True) -> sqlite3.Connection:
    """为 SQLite 连接开启 WAL 模式与忙等待超时，并读取校验实际生效值。

    - 磁盘库要求 journal_mode 实际为 'wal'，内存库允许 'memory'；
    - busy_timeout 要求实际生效值 >= timeout_ms；
    - strict=True（默认）时任何异常或未生效均明确抛 RuntimeError，不再静默吞错。
    """
    want_ms = max(0, int(timeout_ms))
    try:
        conn.execute(f"PRAGMA busy_timeout = {want_ms}")
        actual_ms_row = conn.execute("PRAGMA busy_timeout").fetchone()
        actual_ms = int(actual_ms_row[0]) if actual_ms_row is not None else -1

        mode_row = conn.execute("PRAGMA journal_mode = WAL").fetchone()
        actual_mode = str(mode_row[0]).lower() if mode_row is not None else ""
        if not actual_mode:
            check_row = conn.execute("PRAGMA journal_mode").fetchone()
            actual_mode = str(check_row[0]).lower() if check_row is not None else ""

        is_mem = _is_memory_db(conn)
        ok_mode = (actual_mode == "wal") or (is_mem and actual_mode == "memory")
        ok_timeout = actual_ms >= want_ms
        if not (ok_mode and ok_timeout):
            msg = f"SQLite PRAGMA 未生效：journal_mode={actual_mode!r}, busy_timeout={actual_ms} (期望 >= {want_ms})"
            if strict:
                raise RuntimeError(msg)
    except Exception as e:
        if strict:
            if isinstance(e, RuntimeError):
                raise
            raise RuntimeError(f"启用 SQLite WAL/busy_timeout 失败：{e}") from e
    return conn


def connect_sqlite(path: Union[str, Path], timeout_ms: int = 5000) -> sqlite3.Connection:
    """打开 SQLite 连接并启用 WAL / busy_timeout（hua-seed 统一的连接入口）。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=max(0.1, int(timeout_ms) / 1000.0))
    return enable_wal(conn, timeout_ms, strict=True)
