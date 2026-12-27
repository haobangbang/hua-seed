#!/usr/bin/env python3
"""Memory recall-frequency tracking (`recall_stats` table).

Tracks how often each memory ID is recalled without mutating the `memories` table
(preserving mtime caches and FTS triggers). Provides a bounded multiplicative boost
`1 + ALPHA * log(1 + n)` with a 10-minute deduplication window.
"""
from __future__ import annotations

import math
import os
import sqlite3
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "memory.db"

ALPHA = 0.05
MIN_GAP_MIN = 10


def _conn():
    c = sqlite3.connect(DB, timeout=10)
    c.execute(
        "CREATE TABLE IF NOT EXISTS recall_stats("
        "mid INTEGER PRIMARY KEY, n INTEGER NOT NULL DEFAULT 0, last TEXT NOT NULL DEFAULT '')"
    )
    return c


def ensure() -> bool:
    """Create the `recall_stats` table if absent."""
    try:
        _conn().close()
        return True
    except Exception:
        return False


def bump(ids, gap_min: int = MIN_GAP_MIN) -> int:
    """Increment recall counts (at most once per `gap_min` minutes per ID)."""
    if os.environ.get("XH_NO_BUMP") == "1":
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
            c.execute(
                "INSERT INTO recall_stats(mid, n, last) VALUES(?, 1, ?) "
                "ON CONFLICT(mid) DO UPDATE SET n = n + 1, last = excluded.last",
                (i, now),
            )
            n_ok += 1
        c.commit()
        c.close()
        return n_ok
    except Exception:
        return 0


def counts() -> dict:
    """Return `{mid: count}`."""
    try:
        c = _conn()
        out = {int(r[0]): int(r[1]) for r in c.execute("SELECT mid, n FROM recall_stats")}
        c.close()
        return out
    except Exception:
        return {}


def weight(n: int) -> float:
    """Multiplicative boost: 0 -> 1.0, 10 -> ~1.12, 100 -> ~1.23."""
    return 1.0 + ALPHA * math.log(1 + max(0, int(n or 0)))


def top(k: int = 10) -> list:
    try:
        c = _conn()
        rows = c.execute(
            "SELECT r.mid, r.n, r.last, substr(m.text, 1, 60) FROM recall_stats r "
            "LEFT JOIN memories m ON m.id = r.mid ORDER BY r.n DESC LIMIT ?",
            (int(k),),
        ).fetchall()
        c.close()
        return [{"mid": r[0], "n": r[1], "last": r[2], "text": r[3] or "(deleted)"} for r in rows]
    except Exception:
        return []


if __name__ == "__main__":
    import sys
    cmd = (sys.argv[1] if len(sys.argv) > 1 else "top").lower()
    if cmd == "top":
        k = int(sys.argv[2]) if len(sys.argv) > 2 else 10
        rows = top(k)
        if not rows:
            print("No recalled memories recorded yet.")
        for r in rows:
            print("#%-5d %3dx  %s  %s" % (r["mid"], r["n"], r["last"][:16], r["text"][:40]))
    else:
        print("Usage: recall_stats.py top [N]")
