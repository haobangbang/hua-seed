#!/usr/bin/env python3
"""hua-seed · Lightweight SQLite task board with live markdown rendering.

Usage:
  board.py init
  board.py add DemoProject "Ship v1 release" --priority 1
  board.py list
  board.py move 3 doing
  board.py board            # Render board.md
"""
from __future__ import annotations

import argparse
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = Path(os.environ.get("HS_BOARD_DB", ROOT / "data" / "board.db"))
OUT = ROOT / "board.md"
CST = timezone(timedelta(hours=8))

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
  id   INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT UNIQUE NOT NULL,
  note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS items (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  project       TEXT NOT NULL,
  title         TEXT NOT NULL,
  status        TEXT NOT NULL DEFAULT 'todo',
  priority      INTEGER NOT NULL DEFAULT 3,
  note          TEXT NOT NULL DEFAULT '',
  due_at        TEXT NOT NULL DEFAULT '',
  job           TEXT NOT NULL DEFAULT '',
  guardian_task INTEGER NOT NULL DEFAULT 0,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);
"""

STATUS_LABELS = {"todo": "Todo", "doing": "In Progress", "blocked": "Blocked", "done": "Done"}
ORDER = ["doing", "blocked", "todo", "done"]


def now() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    from core import state_io
    DB.parent.mkdir(parents=True, exist_ok=True)
    conn = state_io.enable_wal(sqlite3.connect(DB))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(items)")]
    for name, ddl in (
        ("due_at", "TEXT NOT NULL DEFAULT ''"),
        ("job", "TEXT NOT NULL DEFAULT ''"),
        ("guardian_task", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if name not in cols:
            conn.execute(f"ALTER TABLE items ADD COLUMN {name} {ddl}")
            conn.commit()
    return conn


def cmd_init(args: argparse.Namespace) -> None:
    conn = connect()
    conn.close()
    print(f"Board DB ready: {DB}")


def cmd_add(args: argparse.Namespace) -> None:
    conn = connect()
    conn.execute("INSERT OR IGNORE INTO projects(name) VALUES (?)", (args.project,))
    cur = conn.execute(
        "INSERT INTO items(project, title, status, priority, note, due_at, job, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (
            args.project, args.title, args.status, args.priority, args.note,
            getattr(args, "due", "") or "", getattr(args, "job", "") or "", now(), now(),
        ),
    )
    conn.commit()
    extra = f", due {args.due} ({args.job})" if getattr(args, "due", "") and getattr(args, "job", "") else ""
    print(f"#{cur.lastrowid} [{args.project}] {args.title} ({STATUS_LABELS[args.status]}{extra})")
    conn.close()


def cmd_list(args: argparse.Namespace) -> None:
    conn = connect()
    sql = "SELECT * FROM items WHERE status != 'done'"
    params: list = []
    if args.project:
        sql += " AND project=?"
        params.append(args.project)
    sql += " ORDER BY priority, id"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    if not rows:
        print("No open tasks.")
        return
    for r in rows:
        print(f"#{r['id']} [{r['project']}] {STATUS_LABELS[r['status']]} P{r['priority']} — {r['title']}")
        if r["note"]:
            print(f"    {r['note']}")


def cmd_move(args: argparse.Namespace) -> None:
    conn = connect()
    conn.execute("UPDATE items SET status=?, updated_at=? WHERE id=?", (args.status, now(), args.id))
    conn.commit()
    row = conn.execute("SELECT * FROM items WHERE id=?", (args.id,)).fetchone()
    conn.close()
    if not row:
        print("Task not found.")
        return
    print(f"#{row['id']} moved to [{STATUS_LABELS[args.status]}]: {row['title']}")
    sync()


def render(write: bool = False) -> str:
    """Render board markdown live from SQLite so prompts never read stale snapshots."""
    conn = connect()
    rows = conn.execute("SELECT * FROM items ORDER BY priority, id").fetchall()
    projects = conn.execute("SELECT * FROM projects ORDER BY name").fetchall()
    conn.close()

    lines = ["# hua-seed · Task Board", "", f"Updated: {now()[:16]}"]

    counts = {s: sum(1 for r in rows if r["status"] == s) for s in ORDER}
    lines += [
        "",
        "| In Progress | Blocked | Todo | Done |",
        "|---|---|---|---|",
        f"| {counts['doing']} | {counts['blocked']} | {counts['todo']} | {counts['done']} |",
        "",
    ]
    if not (counts["doing"] or counts["blocked"] or counts["todo"]):
        lines += ["(No open items — all listed tasks are completed.)", ""]

    for s in ORDER:
        group = [r for r in rows if r["status"] == s]
        if not group:
            continue
        lines += [f"## {STATUS_LABELS[s]} ({len(group)})", ""]
        for r in group:
            star = "★" * (4 - min(r["priority"], 3)) if r["priority"] <= 3 else ""
            lines.append(f"- **[{r['project']}]** {r['title']} `#{r['id']}` {star}")
            if r["note"]:
                lines.append(f"  - {r['note']}")
        lines.append("")

    if projects:
        lines += ["## Projects", ""]
        for p in projects:
            n = sum(1 for r in rows if r["project"] == p["name"] and r["status"] != "done")
            lines.append(f"- {p['name']} ({n} open)")

    text = "\n".join(lines) + "\n"
    if write:
        OUT.write_text(text, "utf-8")
    return text


def sync() -> bool:
    """Rewrite `board.md` if its content differs from SQLite (ignoring timestamp line)."""
    try:
        cur = OUT.read_text("utf-8") if OUT.exists() else ""
    except Exception:
        cur = ""
    new = render()
    strip = lambda t: "\n".join(l for l in t.splitlines() if not l.startswith("Updated:"))
    if strip(cur) == strip(new):
        return False
    render(write=True)
    return True


def cmd_board(args: argparse.Namespace) -> None:
    text = render(write=True)
    print(f"Board updated: {OUT} ({len(text)} chars)")


def cmd_stats(args: argparse.Namespace) -> None:
    conn = connect()
    rows = conn.execute("SELECT status, COUNT(*) c FROM items GROUP BY status").fetchall()
    conn.close()
    for r in rows:
        print(f"{STATUS_LABELS.get(r['status'], r['status'])}: {r['c']}")


def main() -> None:
    ap = argparse.ArgumentParser(description="hua-seed · Task Board")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init").set_defaults(func=cmd_init)

    a = sub.add_parser("add")
    a.add_argument("project")
    a.add_argument("title")
    a.add_argument("--status", choices=list(STATUS_LABELS), default="todo")
    a.add_argument("--priority", type=int, default=3)
    a.add_argument("--note", default="")
    a.add_argument("--due", default="", help="Optional due timestamp, e.g. 2026-10-23 09:00")
    a.add_argument("--job", default="", help="Optional scheduled mission job name")
    a.set_defaults(func=cmd_add)

    l = sub.add_parser("list")
    l.add_argument("--project")
    l.set_defaults(func=cmd_list)

    m = sub.add_parser("move")
    m.add_argument("id", type=int)
    m.add_argument("status", choices=list(STATUS_LABELS))
    m.set_defaults(func=cmd_move)

    sub.add_parser("board").set_defaults(func=cmd_board)
    sub.add_parser("stats").set_defaults(func=cmd_stats)
    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
