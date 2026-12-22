"""hua-seed（花种）轻量 SQLite 任务调度器。

支持三种任务：`remind`（到点通过统一 notifier 通知）、`think`（app.py think）、
`surf`（app.py surf）。每次执行检查退出码；失败写入 failed / last_fail 并通知，
绝不把失败静默标成 done。所有时间使用 UTC+8，存储为 ISO 字符串。
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from core import config, state_io
from core.adapters import notifier

ROOT = config.ROOT
DATA = config.data_dir()
DB = DATA / "guardian.db"
CST = timezone(timedelta(hours=8))
ACTIONS = ("remind", "think", "surf")

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL,
  title TEXT NOT NULL,
  due_at TEXT NOT NULL,
  repeat_rule TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL,
  payload TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'pending',
  last_run TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT ''
);
"""


def now() -> datetime:
    return datetime.now(CST)


def iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=CST)
    return dt.astimezone(CST).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    conn = state_io.connect_sqlite(DB)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def parse_when(when: str, *, base: Optional[datetime] = None) -> datetime:
    """解析提醒时间：YYYY-MM-DD HH:MM / ISO / HH:MM（今天，过点则明天）/ +30m / +2h。"""
    raw = str(when or "").strip()
    cur = base or now()
    if not raw:
        raise ValueError("缺少提醒时间")
    m = re.fullmatch(r"\+(\d+)\s*([mhd])", raw, re.I)
    if m:
        n, unit = int(m.group(1)), m.group(2).lower()
        return cur + (timedelta(minutes=n) if unit == "m" else timedelta(hours=n) if unit == "h" else timedelta(days=n))
    try:
        dt = datetime.fromisoformat(raw)
        return dt.replace(tzinfo=CST) if dt.tzinfo is None else dt.astimezone(CST)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%m-%d %H:%M"):
        try:
            dt = datetime.strptime(raw, fmt)
            if fmt == "%m-%d %H:%M":
                dt = dt.replace(year=cur.year)
            dt = dt.replace(tzinfo=CST)
            if fmt == "%Y-%m-%d %H:%M" and dt < cur - timedelta(minutes=1):
                return dt
            return dt
        except ValueError:
            continue
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", raw)
    if m:
        dt = cur.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
        if dt <= cur:
            dt += timedelta(days=1)
        return dt
    raise ValueError("时间格式看不懂：%s（可用 YYYY-MM-DD HH:MM、HH:MM、+30m）" % raw)


def _parse_repeat(rule: str) -> tuple:
    r = str(rule or "").strip()
    if not r:
        return ("", 0, 0, 0)
    m = re.fullmatch(r"daily:(\d{1,2}):(\d{2})", r)
    if m and 0 <= int(m.group(1)) <= 23 and 00 <= int(m.group(2)) <= 59:
        return ("daily", 0, int(m.group(1)), int(m.group(2)))
    m = re.fullmatch(r"weekly:([1-7]):(\d{1,2}):(\d{2})", r)
    if m and 0 <= int(m.group(2)) <= 23 and 0 <= int(m.group(3)) <= 59:
        return ("weekly", int(m.group(1)), int(m.group(2)), int(m.group(3)))
    raise ValueError("repeat 只支持空、daily:HH:MM、weekly:D:HH:MM")


def next_due(row, after: Optional[datetime] = None) -> Optional[str]:
    """计算周期任务的下一次时间；一次性任务返回 None。"""
    kind, dow, hh, mm = _parse_repeat(str(row["repeat_rule"] or ""))
    if not kind:
        return None
    base = after or now()
    try:
        old = datetime.fromisoformat(str(row["due_at"]))
        if old.tzinfo is None:
            old = old.replace(tzinfo=CST)
        if old > base:
            base = old
    except Exception:
        pass
    if kind == "daily":
        nxt = base.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if nxt <= base:
            nxt += timedelta(days=1)
        return iso(nxt)
    nxt = base.replace(hour=hh, minute=mm, second=0, microsecond=0)
    delta = (dow - base.isoweekday()) % 7
    nxt += timedelta(days=delta)
    if nxt <= base:
        nxt += timedelta(days=7)
    return iso(nxt)


def add(title: str, when: str = "", *, action: str = "remind", payload: dict | str = None,
        repeat: str = "", due_at: Optional[str] = None) -> int:
    """新增一条任务，返回 id。when 或 due_at 至少给一个。"""
    if action not in ACTIONS:
        raise ValueError("action 只支持：%s" % " / ".join(ACTIONS))
    if not str(title or "").strip():
        raise ValueError("标题不能为空")
    _parse_repeat(repeat)
    dt = datetime.fromisoformat(due_at) if due_at else parse_when(when)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=CST)
    if isinstance(payload, str):
        try:
            json.loads(payload)
            payload_s = payload
        except Exception:
            payload_s = json.dumps({"text": payload}, ensure_ascii=False)
    else:
        payload_s = json.dumps(payload or {}, ensure_ascii=False)
    conn = connect()
    try:
        cur = conn.execute(
            "INSERT INTO tasks(created_at,title,due_at,repeat_rule,action,payload,status) VALUES(?,?,?,?,?,?,'pending')",
            (iso(now()), str(title).strip()[:200], iso(dt), str(repeat or "").strip(), action, payload_s),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def list_tasks(status: str = "pending") -> list:
    conn = connect()
    try:
        if status:
            rows = conn.execute("SELECT * FROM tasks WHERE status=? ORDER BY due_at,id", (status,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM tasks ORDER BY due_at,id").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def cancel(task_id: int) -> bool:
    conn = connect()
    try:
        cur = conn.execute("UPDATE tasks SET status='cancelled', note='已取消' WHERE id=? AND status='pending'",
                           (int(task_id),))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def _notify_fail(task: dict, reason: str) -> None:
    try:
        notifier.send("任务失败 #%s：%s\n%s" % (task.get("id"), task.get("title"), reason[:300]),
                      channel="guardian")
    except Exception:
        pass


def _finish(row: dict, ok: bool, note: str = "") -> None:
    reason = " ".join(str(note or "未知错误").split())[:200]
    nd = next_due(row) if ok or str(row.get("repeat_rule") or "").strip() else None
    conn = connect()
    try:
        if nd:
            conn.execute(
                "UPDATE tasks SET due_at=?, last_run=?, note=?, status='pending' WHERE id=?",
                (nd, iso(now()), "" if ok else ("last_fail:" + reason), int(row["id"])),
            )
        else:
            conn.execute(
                "UPDATE tasks SET status=?, last_run=?, note=? WHERE id=?",
                ("done" if ok else "failed", iso(now()),
                 "" if ok else ("fail:" + reason), int(row["id"])),
            )
        conn.commit()
    finally:
        conn.close()


def fire(row: dict) -> tuple[bool, str]:
    """真正执行一条任务；返回 (ok, detail)。失败不抛给调度循环。"""
    action = str(row.get("action") or "")
    if action == "remind":
        try:
            payload = json.loads(row.get("payload") or "{}")
        except Exception:
            payload = {}
        text = str((payload or {}).get("text") or row.get("title") or "").strip()
        ok, detail = notifier.send(text or str(row.get("title") or ""), channel="remind")
        if not ok:
            _finish(row, False, detail)
            _notify_fail(row, detail)
            return False, detail
        _finish(row, True)
        return True, detail
    if action in ("think", "surf"):
        try:
            r = subprocess.run([sys.executable, str(ROOT / "app.py"), action],
                               cwd=ROOT, capture_output=True, text=True,
                               timeout=180 if action == "think" else 300)
            out = ((r.stdout or "") + (r.stderr or "")).strip()
            if r.returncode != 0:
                detail = (r.stderr or r.stdout or ("exit %s" % r.returncode)).strip()[:200]
                _finish(row, False, detail)
                _notify_fail(row, detail)
                return False, detail
            _finish(row, True)
            return True, out[:200]
        except Exception as e:
            detail = "%s: %s" % (type(e).__name__, e)
            _finish(row, False, detail)
            _notify_fail(row, detail)
            return False, detail
    detail = "不支持的 action：%s" % action
    _finish(row, False, detail)
    _notify_fail(row, detail)
    return False, detail


def tick(limit: int = 20) -> list:
    """执行所有到期 pending 任务，返回 [(id, ok, detail)]。"""
    cur = now()
    conn = connect()
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM tasks WHERE status='pending' ORDER BY due_at,id LIMIT ?", (int(limit),)).fetchall()]
    finally:
        conn.close()
    results = []
    for row in rows:
        try:
            due = datetime.fromisoformat(str(row.get("due_at") or ""))
            if due.tzinfo is None:
                due = due.replace(tzinfo=CST)
            if due > cur + timedelta(seconds=1):
                continue
        except Exception:
            continue
        ok, detail = fire(row)
        results.append((row["id"], ok, detail))
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="hua-seed 轻量任务调度器")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_add = sub.add_parser("add")
    p_add.add_argument("title")
    p_add.add_argument("--at", default="")
    p_add.add_argument("--action", default="remind", choices=ACTIONS)
    p_add.add_argument("--repeat", default="")
    p_add.add_argument("--text", default="")
    sub.add_parser("list")
    p_cancel = sub.add_parser("cancel")
    p_cancel.add_argument("id", type=int)
    sub.add_parser("tick")
    a = ap.parse_args(argv)
    if a.cmd == "add":
        tid = add(a.title, a.at, action=a.action, payload={"text": a.text or a.title}, repeat=a.repeat)
        print("已添加任务 #%d" % tid)
    elif a.cmd == "list":
        for t in list_tasks():
            print("#%s [%s] %s · %s · %s" % (t["id"], t["action"], t["due_at"], t["title"], t["repeat_rule"]))
    elif a.cmd == "cancel":
        print("已取消" if cancel(a.id) else "没有找到可取消的任务")
    else:
        for tid, ok, detail in tick():
            print("#%s %s %s" % (tid, "ok" if ok else "FAILED", detail))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
