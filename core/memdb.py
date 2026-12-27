#!/usr/bin/env python3
"""Memory sandbox (`XH_MEM_SANDBOX=1`).

Redirects `data/memory.db` reads/writes to `data/memory-sandbox.db` during testing:
- Uses SQLite's Backup API to clone the schema (including FTS & triggers) into a temp file;
- Clears every data table in `CLEAR_TABLES` and verifies zero remaining rows before publishing;
- Never mutates a single byte of the real database.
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
    """Return the active memory database path."""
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
    """Clone `src_path` via SQLite Backup API, clear all data tables, and assert zero rows."""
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
        for t in CLEAR_TABLES:
            if t in existing:
                cnt = int(dst.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
                if cnt != 0:
                    raise RuntimeError(f"Sandbox clear verification failed: table {t} still has {cnt} row(s)")
        dst.execute("VACUUM")
    finally:
        try:
            if dst is not None:
                dst.close()
        finally:
            src.close()


def ensure() -> Path:
    """Create the sandbox DB atomically under thread + file locks if it does not yet exist."""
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
    """Activate sandbox: set `HS_DB` and redirect `sqlite3.connect` calls targeting the real DB."""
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
            if (
                d == real_s
                or d.endswith("/data/memory.db")
                or d == "data/memory.db"
                or os.path.abspath(d) == real_s
            ):
                database = sb_s
        except Exception:
            pass
        return _real_connect(database, *a, **k)

    sqlite3.connect = _connect
    sqlite3._xh_sandbox_patched = True
    return sb


if __name__ == "__main__":
    print("Sandbox enabled:", on())
    print("Active DB:", path())
    print("Exists:", path().exists())
