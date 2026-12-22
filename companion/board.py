#!/usr/bin/env python3
"""hua-seed（花种） · 任务看板

把"项目 → 任务 → 状态"管起来，生成一页看板（board.md），跨会话都看得到。

用法：
  board.py init
  board.py add 盖世汽车 "示例项目A第八批交付" --priority 1
  board.py list
  board.py move 3 doing
  board.py board            # 生成 board.md
"""

from __future__ import annotations

import argparse
import os
import sqlite3
from datetime import datetime, timezone, timedelta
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
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  project    TEXT NOT NULL,
  title      TEXT NOT NULL,
  status     TEXT NOT NULL DEFAULT 'todo',   -- todo / doing / blocked / done
  priority   INTEGER NOT NULL DEFAULT 3,     -- 1 最高
  note       TEXT NOT NULL DEFAULT '',
  due_at     TEXT NOT NULL DEFAULT '',       -- 到点自己干的活，留空就是普通待办
  job        TEXT NOT NULL DEFAULT '',       -- missions.py 里的活：brief/review/...
  guardian_task INTEGER NOT NULL DEFAULT 0,  -- 已经排进守护进程的任务 id
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
"""

STATUS_CN = {"todo": "待办", "doing": "进行中", "blocked": "卡住了", "done": "完成"}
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
    for name, ddl in (("due_at", "TEXT NOT NULL DEFAULT ''"),
                      ("job", "TEXT NOT NULL DEFAULT ''"),
                      ("guardian_task", "INTEGER NOT NULL DEFAULT 0")):
        if name not in cols:
            conn.execute(f"ALTER TABLE items ADD COLUMN {name} {ddl}")
            conn.commit()
    return conn


def cmd_init(args: argparse.Namespace) -> None:
    conn = connect()
    conn.close()
    print(f"任务库就绪：{DB}")


def cmd_add(args: argparse.Namespace) -> None:
    conn = connect()
    conn.execute("INSERT OR IGNORE INTO projects(name) VALUES (?)", (args.project,))
    cur = conn.execute(
        "INSERT INTO items(project, title, status, priority, note, due_at, job, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (args.project, args.title, args.status, args.priority, args.note,
         getattr(args, "due", "") or "", getattr(args, "job", "") or "", now(), now()),
    )
    conn.commit()
    extra = f"，到 {args.due} 自己干 {args.job}" if getattr(args, "due", "") and getattr(args, "job", "") else ""
    print(f"#{cur.lastrowid} [{args.project}] {args.title}（{STATUS_CN[args.status]}{extra}）")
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
        print("没有进行中的任务。")
        return
    for r in rows:
        print(f"#{r['id']} [{r['project']}] {STATUS_CN[r['status']]} P{r['priority']} — {r['title']}")
        if r["note"]:
            print(f"    {r['note']}")


def cmd_move(args: argparse.Namespace) -> None:
    conn = connect()
    conn.execute("UPDATE items SET status=?, updated_at=? WHERE id=?", (args.status, now(), args.id))
    conn.commit()
    row = conn.execute("SELECT * FROM items WHERE id=?", (args.id,)).fetchone()
    conn.close()
    if not row:
        print("没这个任务。")
        return
    print(f"#{row['id']} 移到「{STATUS_CN[args.status]}」：{row['title']}")
    sync()      # 库变完立刻同步文件，别让生成物又旧下去（2026-11-01）


def render(write: bool = False) -> str:
    """按**库里的现状**渲染看板，返回文本。

    2026-11-01：`board.md` 是生成出来的快照，可它从 10-22 起就没人重新生成——
    库里的四条 10-23 就全做完了，文件里还写着"进行中：示例项目A第八批"。
    她的念头读的是这个文件，于是 11-09 还在催一件早就交了的片子。
    现在 thinker / planner 都改读 `render()`（现算），文件只给人看，并在库变时自动同步。
    """
    conn = connect()
    rows = conn.execute("SELECT * FROM items ORDER BY priority, id").fetchall()
    projects = conn.execute("SELECT * FROM projects ORDER BY name").fetchall()
    conn.close()

    lines = ["# hua-seed（花种） · 任务看板", "", f"更新：{now()[:16]}"]

    counts = {s: sum(1 for r in rows if r["status"] == s) for s in ORDER}
    lines += ["", "| 进行中 | 卡住了 | 待办 | 完成 |", "|---|---|---|---|",
              f"| {counts['doing']} | {counts['blocked']} | {counts['todo']} | {counts['done']} |", ""]
    # 2026-11-04：什么在办的事都没有时，要说清楚"是全都做完了"，不能只留一张空表——
    # 她的念头把"进行中 0"读成了"一件没开"，11-03/11-04 两次又去催早就交了的示例项目A。
    if not (counts["doing"] or counts["blocked"] or counts["todo"]):
        lines += ["（现在没有在办的事，下面这些都已经做完了。）", ""]

    for s in ORDER:
        group = [r for r in rows if r["status"] == s]
        if not group:
            continue
        lines += [f"## {STATUS_CN[s]}（{len(group)}）", ""]
        for r in group:
            star = "★" * (4 - min(r["priority"], 3)) if r["priority"] <= 3 else ""
            lines.append(f"- **[{r['project']}]** {r['title']} `#{r['id']}` {star}")
            if r["note"]:
                lines.append(f"  - {r['note']}")
        lines.append("")

    if projects:
        lines += ["## 项目", ""]
        for p in projects:
            n = sum(1 for r in rows if r["project"] == p["name"] and r["status"] != "done")
            lines.append(f"- {p['name']}（未完成 {n}）")

    text = "\n".join(lines) + "\n"
    if write:
        OUT.write_text(text, "utf-8")
    return text


def sync() -> bool:
    """文件跟库不一致就重写。返回有没有动过（给体检和工具用）。"""
    try:
        cur = OUT.read_text("utf-8") if OUT.exists() else ""
    except Exception:
        cur = ""
    new = render()
    # 只比内容，不比"更新："那一行的时间戳
    strip = lambda t: "\n".join(l for l in t.splitlines() if not l.startswith("更新："))
    if strip(cur) == strip(new):
        return False
    render(write=True)
    return True


def cmd_board(args: argparse.Namespace) -> None:
    text = render(write=True)
    print(f"看板已更新：{OUT}（{len(text)} 字）")


def cmd_stats(args: argparse.Namespace) -> None:
    conn = connect()
    rows = conn.execute("SELECT status, COUNT(*) c FROM items GROUP BY status").fetchall()
    conn.close()
    for r in rows:
        print(f"{STATUS_CN.get(r['status'], r['status'])}：{r['c']}")


def main() -> None:
    ap = argparse.ArgumentParser(description="hua-seed（花种） · 任务看板")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init").set_defaults(func=cmd_init)

    a = sub.add_parser("add")
    a.add_argument("project")
    a.add_argument("title")
    a.add_argument("--status", choices=list(STATUS_CN), default="todo")
    a.add_argument("--priority", type=int, default=3)
    a.add_argument("--note", default="")
    a.add_argument("--due", default="", help="到点自己干的时间，如 2026-10-23 09:00")
    a.add_argument("--job", default="", help="干什么活（missions.py jobs 里那些）")
    a.set_defaults(func=cmd_add)

    l = sub.add_parser("list")
    l.add_argument("--project")
    l.set_defaults(func=cmd_list)

    m = sub.add_parser("move")
    m.add_argument("id", type=int)
    m.add_argument("status", choices=list(STATUS_CN))
    m.set_defaults(func=cmd_move)

    sub.add_parser("board").set_defaults(func=cmd_board)
    sub.add_parser("stats").set_defaults(func=cmd_stats)
    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
