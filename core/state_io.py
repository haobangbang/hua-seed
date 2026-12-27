#!/usr/bin/env python3
"""hua-seed · Concurrency-safe state I/O and verified SQLite WAL helpers.

Pure Python 3.9+ standard library:
- Cross-process `fcntl.flock` locks around read-modify-write JSON updates;
- Atomic temp-file + fsync + os.replace writes;
- Strict SQLite PRAGMA verification (`journal_mode=WAL`, `busy_timeout >= timeout_ms`).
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
    """Cross-process exclusive lock using an adjacent `.lock` file."""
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
    """Atomically write text via a PID/thread-isolated temp file and os.replace."""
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
    """Atomically write JSON data."""
    text = json.dumps(data, ensure_ascii=False, indent=indent)
    atomic_write_text(path, text)


def load_json(path: Union[str, Path], default: Any) -> Any:
    """Safely read JSON; return a shallow copy of `default` on missing/corrupt files."""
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
    """Perform read -> update -> atomic write inside a cross-process file lock."""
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
    """Enable SQLite WAL mode and busy_timeout, verifying that both PRAGMAs took effect.

    - Disk DBs must report `journal_mode == 'wal'`; in-memory DBs may report `'memory'`.
    - `busy_timeout` must be >= `timeout_ms`.
    - When `strict=True` (default), raises `RuntimeError` instead of silently ignoring failures.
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
            msg = f"SQLite PRAGMA did not take effect: journal_mode={actual_mode!r}, busy_timeout={actual_ms} (expected >= {want_ms})"
            if strict:
                raise RuntimeError(msg)
    except Exception as e:
        if strict:
            if isinstance(e, RuntimeError):
                raise
            raise RuntimeError(f"Failed to enable SQLite WAL/busy_timeout: {e}") from e
    return conn


def connect_sqlite(path: Union[str, Path], timeout_ms: int = 5000) -> sqlite3.Connection:
    """Open a SQLite connection with verified WAL mode and busy_timeout."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=max(0.1, int(timeout_ms) / 1000.0))
    return enable_wal(conn, timeout_ms, strict=True)
