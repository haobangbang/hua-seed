#!/usr/bin/env python3
"""hua-seed · Lightweight SQLite event bus for unifying inbound triggers."""
import json
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "events.db"


def conn():
    DB.parent.mkdir(exist_ok=True)
    c = sqlite3.connect(DB, timeout=10)
    c.execute("""CREATE TABLE IF NOT EXISTS events(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts REAL NOT NULL, source TEXT NOT NULL, kind TEXT NOT NULL,
        payload TEXT NOT NULL DEFAULT '{}', priority INTEGER NOT NULL DEFAULT 5,
        dedupe TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'new',
        handled_at REAL DEFAULT 0, result TEXT DEFAULT '')""")
    c.execute("CREATE INDEX IF NOT EXISTS i_status ON events(status, priority)")
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS i_dedupe ON events(dedupe) WHERE dedupe != ''")
    return c


def push(source, kind, payload=None, priority=5, dedupe=""):
    c = conn()
    try:
        cur = c.execute(
            "INSERT INTO events(ts,source,kind,payload,priority,dedupe) VALUES(?,?,?,?,?,?)",
            (time.time(), source, kind, json.dumps(payload or {}, ensure_ascii=False), priority, dedupe),
        )
        c.commit()
        return cur.lastrowid
    except sqlite3.IntegrityError:
        return 0
    finally:
        c.close()


def pop(limit=3):
    c = conn()
    rows = c.execute(
        "SELECT id,ts,source,kind,payload,priority FROM events WHERE status='new' "
        "ORDER BY priority ASC, ts ASC LIMIT ?",
        (limit,),
    ).fetchall()
    for r in rows:
        c.execute("UPDATE events SET status='doing' WHERE id=?", (r[0],))
    c.commit()
    c.close()
    return [
        {"id": r[0], "ts": r[1], "source": r[2], "kind": r[3], "payload": json.loads(r[4] or "{}"), "priority": r[5]}
        for r in rows
    ]


def ack(eid, result=""):
    c = conn()
    c.execute(
        "UPDATE events SET status='done', handled_at=?, result=? WHERE id=?",
        (time.time(), str(result)[:500], eid),
    )
    c.commit()
    c.close()


def fail(eid, result=""):
    c = conn()
    c.execute(
        "UPDATE events SET status='failed', handled_at=?, result=? WHERE id=?",
        (time.time(), str(result)[:500], eid),
    )
    c.commit()
    c.close()


def recent(n=50):
    c = conn()
    rows = c.execute(
        "SELECT id,ts,source,kind,status,substr(result,1,120) FROM events ORDER BY id DESC LIMIT ?",
        (n,),
    ).fetchall()
    c.close()
    return [{"id": r[0], "ts": r[1], "source": r[2], "kind": r[3], "status": r[4], "result": r[5]} for r in rows]


def last_event_ts():
    c = conn()
    r = c.execute("SELECT MAX(ts) FROM events WHERE status IN ('done','failed')").fetchone()
    c.close()
    return float(r[0] or 0)


if __name__ == "__main__":
    import sys
    a = sys.argv[1] if len(sys.argv) > 1 else "recent"
    if a == "push":
        print(push("cli", sys.argv[2], {"text": sys.argv[3] if len(sys.argv) > 3 else ""}))
    else:
        print(json.dumps(recent(20), ensure_ascii=False, indent=1))
