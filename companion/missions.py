#!/usr/bin/env python3
"""hua-seed（花种） · 差事（mission）

到点要干的活，和干完之后留下的汇报。
- 只跑白名单里的活，不执行任意命令
- 每干一次写一条汇报进 data/reports.jsonl，默认未读
- 失败自动重试一次（学 Aivy 的 AUTO_FOLLOWUP），再失败就如实记失败
- 看板上带时间、带活儿的条目，可以一键排进守护进程

用法：
  python3 missions.py jobs                # 能干哪些活
  python3 missions.py run brief           # 现在就干一件
  python3 missions.py report              # 看未读汇报
  python3 missions.py report --all        # 看全部
  python3 missions.py read 3              # 读第 3 条全文（并标已读）
  python3 missions.py done 3              # 只标已读
  python3 missions.py sync                # 把看板到期的活排进守护进程
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
REPORTS = DATA / "reports.jsonl"
INBOX = DATA / "inbox.jsonl"   # 需要并回主对话的那一句
GUARDIAN_DB = DATA / "guardian.db"
BOARD_DB = DATA / "board.db"
CST = timezone(timedelta(hours=8))

# 有的活要跑很久（读书要逐章写笔记），单独给超时；2026-12-22 补上 reading_will 与 reading 对齐
TIMEOUTS = {"think": 180, "surf": 300, "health": 120}

# 白名单：名字 → (脚本, 参数, 说明)
JOB_LABEL = {
    "think": "自主思考", "surf": "冲浪", "health": "健康检查",
}

JOBS: dict[str, tuple[str, list[str], str]] = {
    "think": ("app.py", ["think"], "自主思考"),
    "surf": ("app.py", ["surf"], "轻量冲浪（GitHub Trending 每日一次）"),
    "health": ("app.py", ["health"], "健康检查"),
}


def now_iso() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def _summary(text: str, limit: int = 90, prefer_last: bool = False) -> str:
    lines = [ln.strip(" ·-─") for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ""          # 没输出就当没发生，别生成"干完了，没输出"这种废话
    if prefer_last:
        # 2026-10-30：归档这类活前面是逐条打印（[466] …promise · ★5），
        # 真正的人话总结在最后一行。取第一句会弹出一行数据库元数据给他看。
        line = next((ln for ln in reversed(lines[-5:]) if len(ln) >= 8), lines[-1])
        return line[:limit] + ("…" if len(line) > limit else "")
    # 挑第一句像话的（跳过太短的小标题），实在没有就用最后一句
    line = next((ln for ln in lines[:5] if len(ln) >= 6), lines[-1])
    return line[:limit] + ("…" if len(line) > limit else "")


# 轻量骨架保留 day 参数兼容；当前内置差事按当天执行。
DAY_JOBS: set = set()


def _obs(status: str, job: str, output: str, origin: str = "schedule") -> None:
    """S2：任务跑完也留一条最终结果（和自主循环用同一套记录）。

    失败也记（business_status=failed），不抛异常——差事失败不能连累守护进程。
    """
    try:
        from core import obs
        obs.record("task_result", action_id=obs.new_action_id(), trigger="task", origin=origin,
                   business_status=status, action=job,
                   observation_status="ok" if status == "completed" else "failed",
                   extra={"summary": (output or "").strip().splitlines()[-1][:120] if output else ""})
    except Exception:
        pass


def run_job(name: str, attempts: int = 2, day: str = "") -> tuple[str, str, str]:
    """跑一件活。失败重试一次。返回 (status, summary, output)。day=补哪一天（空=今天）。"""
    if name not in JOBS:
        return "failed", f"没有这件活：{name}", f"可用的活：{', '.join(sorted(JOBS))}"
    script, extra, _ = JOBS[name]
    extra = list(extra)
    if day and name in DAY_JOBS:
        extra += ["--day", day]
    last_err = ""
    for attempt in range(1, attempts + 1):
        cmd = [sys.executable, str(ROOT / script)] + extra
        try:
            r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                               timeout=int(TIMEOUTS.get(name, 300)))
            out = (r.stdout or "").strip()
            err = (r.stderr or "").strip()
            if r.returncode == 0:
                _obs("completed", name, out or err)
                return "ok", _summary(out or err, prefer_last=name in ("archive_day",)), out or err
            last_err = (err or out or f"退出码 {r.returncode}").strip()
        except Exception as e:  # noqa: BLE001 - 差事失败不该弄死守护进程
            last_err = f"{type(e).__name__}: {e}"
    tail = last_err.splitlines()[-1][:200] if last_err else "未知错误"
    _obs("failed", name, last_err)
    return "failed", f"失败：{tail}", last_err


def load_reports() -> list[dict]:
    if not REPORTS.exists():
        return []
    out: list[dict] = []
    for i, line in enumerate(REPORTS.read_text("utf-8").splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        rec.setdefault("id", i)
        rec.setdefault("read", False)
        out.append(rec)
    return out


def save_reports(rows: list[dict]) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = REPORTS.with_suffix(".jsonl.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    tmp.replace(REPORTS)


def add_report(job: str, status: str, summary: str, output: str,
               task_id: int | None = None) -> dict:
    if "QUIET" in str(output or "") or not (summary or "").strip():
        return None
    if job == "voice" and "语音在跑" in str(output or ""):
        return None
    rows = load_reports()
    rec = {
        "id": (rows[-1]["id"] + 1) if rows else 1,
        "ts": now_iso(),
        "job": job,
        "status": status,
        "summary": summary,
        "output": output[-4000:],
        "task_id": task_id,
        "read": False,
    }
    DATA.mkdir(parents=True, exist_ok=True)
    with REPORTS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def append_inbox(text: str, kind: str = "report") -> None:
    """把一句话塞进主对话的收件箱，工作台会把它并进聊天记录。"""
    DATA.mkdir(parents=True, exist_ok=True)
    text = text.replace(str(ROOT), "~").replace(str(ROOT.parent), "~")
    rec = {"ts": now_iso(), "text": text, "kind": kind}
    with INBOX.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def run_and_report(job: str, task_id: int | None = None, inbox: bool = True,
                   day: str = "") -> tuple[str, str]:
    """守护进程用：干活 + 留汇报；需要的话再并一句回主对话。day=补哪一天。"""
    status, summary, output = run_job(job, day=day)
    if "QUIET" in (output or ""):
        return "ok", ""
    if "没输出" in (summary or ""):
        summary = ""   # 只是看了一眼，没动手，不打扰
    add_report(job, status, summary, output, task_id)
    if inbox:
        prefix = "（后台）" if status == "ok" else "（后台，没办成）"
        append_inbox(f"{prefix}{JOB_LABEL.get(job, job)}：{summary}")
    return status, summary


def run_batch(jobs: list[str], task_id: int | None = None) -> tuple[str, str]:
    """几件活同时干，全干完再合成一条汇报（学 Aivy 的 dispatch_batch）。"""
    from concurrent.futures import ThreadPoolExecutor
    jobs = jobs[:5]
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        results = list(pool.map(lambda j: (j,) + run_job(j), jobs))
    ok = [r for r in results if r[1] == "ok"]
    bad = [r for r in results if r[1] != "ok"]
    status = "ok" if not bad else ("partial" if ok else "failed")
    head = f"{len(ok)} 件办成" + (f"、{len(bad)} 件没办成" if bad else "")
    detail = "；".join(f"{JOB_LABEL.get(j, j)}：{summary}" for j, _, summary, _ in results)
    output = "\n\n".join(f"## {JOB_LABEL.get(j, j)} · {st}\n{o}" for j, st, _, o in results)
    add_report("batch:" + ",".join(jobs), status, f"{head}。{detail}"[:180], output, task_id)
    append_inbox(f"（后台）{head}。{detail}"[:180])
    return status, f"{head}。{detail}"


def unread_count() -> int:
    return sum(1 for r in load_reports() if not r.get("read"))


# ---------- 命令行 ----------

def cmd_jobs(args: argparse.Namespace) -> None:
    print("能干的活：")
    for name, (_, _, desc) in sorted(JOBS.items()):
        print(f"  {name:<8} {desc}")


def cmd_run(args: argparse.Namespace) -> None:
    status, summary, output = run_job(args.job)
    if "QUIET" in (output or ""):
        return
    rec = add_report(args.job, status, summary, output)
    if rec is None:
        return            # 静默差事：不写汇报、不打印
    print(f"[{rec['id']}] {args.job} · {status} · {summary}")
    if args.verbose and output:
        print("-" * 40)
        print(output)


def cmd_batch(args: argparse.Namespace) -> None:
    status, summary = run_batch(args.jobs)
    print(f"{status}：{summary}")


def cmd_report(args: argparse.Namespace) -> None:
    rows = load_reports()
    if not args.all:
        rows = [r for r in rows if not r.get("read")]
    if not rows:
        print("没有未读汇报。" if not args.all else "还没有任何汇报。")
        return
    for r in rows[::-1]:
        mark = "●" if not r.get("read") else "○"
        print(f"{mark} [{r['id']}] {r['ts'][5:16]} · {r['job']} · {r['status']}")
        print(f"    {r['summary']}")
    if not args.all:
        print("\n（读全文：missions.py read <id>）")


def _mark(args: argparse.Namespace) -> None:
    rows = load_reports()
    hit = next((r for r in rows if r["id"] == args.id), None)
    if not hit:
        raise SystemExit(f"没有第 {args.id} 条汇报。")
    if args.full and hit.get("output"):
        print(hit["output"])
        print("-" * 40)
    print(f"[{hit['id']}] {hit['job']} · {hit['status']} · {hit['summary']}")
    for r in rows:
        if r["id"] == args.id:
            r["read"] = True
    save_reports(rows)


def cmd_read(args: argparse.Namespace) -> None:
    args.full = True
    _mark(args)


def cmd_done(args: argparse.Namespace) -> None:
    args.full = False
    _mark(args)


def cmd_sync(args: argparse.Namespace) -> None:
    """把看板上「有截止时间 + 有活儿」的条目，排进守护进程。"""
    if not BOARD_DB.exists():
        print("看板库还没有。先 board.py init。")
        return
    b = sqlite3.connect(BOARD_DB)
    b.row_factory = sqlite3.Row
    cols = [r[1] for r in b.execute("PRAGMA table_info(items)")]
    missing = [c for c in ("due_at", "job", "guardian_task") if c not in cols]
    if missing:
        print(f"看板还缺字段：{', '.join(missing)}（board.py 已带，跑一次 board.py init 补齐）")
        b.close()
        return
    due = b.execute(
        "SELECT * FROM items WHERE status!='done' AND job!='' AND due_at!='' AND guardian_task=0"
    ).fetchall()
    if not due:
        b.close()
        print("没有要排的活。")
        return
    g = sqlite3.connect(GUARDIAN_DB)
    g.execute(
        "CREATE TABLE IF NOT EXISTS tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL,"
        " title TEXT NOT NULL, due_at TEXT NOT NULL, repeat_rule TEXT NOT NULL DEFAULT '',"
        " status TEXT NOT NULL DEFAULT 'pending', last_run TEXT NOT NULL DEFAULT '',"
        " note TEXT NOT NULL DEFAULT '', action TEXT NOT NULL DEFAULT 'notify',"
        " payload TEXT NOT NULL DEFAULT '')"
    )
    cols_g = [r[1] for r in g.execute("PRAGMA table_info(tasks)")]
    if "payload" not in cols_g:
        g.execute("ALTER TABLE tasks ADD COLUMN payload TEXT NOT NULL DEFAULT ''")
    n = 0
    for it in due:
        cur = g.execute(
            "INSERT INTO tasks(created_at, title, due_at, status, note, action, payload) "
            "VALUES (?,?,?,?,?,?,?)",
            (now_iso(), it["title"], it["due_at"], "pending", it["note"], "job", it["job"]),
        )
        b.execute("UPDATE items SET guardian_task=? WHERE id=?", (cur.lastrowid, it["id"]))
        n += 1
    g.commit()
    b.commit()
    g.close()
    b.close()
    print(f"排进守护进程 {n} 件（到点自己干，干完汇报）。")


def main() -> None:
    ap = argparse.ArgumentParser(description="hua-seed（花种） · 差事")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("jobs").set_defaults(func=cmd_jobs)

    r = sub.add_parser("run")
    r.add_argument("job", choices=sorted(JOBS))
    r.add_argument("-v", "--verbose", action="store_true")
    r.set_defaults(func=cmd_run)

    b = sub.add_parser("batch", help="几件活同时干，干完合成一条汇报")
    b.add_argument("jobs", nargs="+", choices=sorted(JOBS))
    b.set_defaults(func=cmd_batch)

    p = sub.add_parser("report")
    p.add_argument("--all", action="store_true")
    p.set_defaults(func=cmd_report)

    rd = sub.add_parser("read")
    rd.add_argument("id", type=int)
    rd.set_defaults(func=cmd_read)

    dn = sub.add_parser("done")
    dn.add_argument("id", type=int)
    dn.set_defaults(func=cmd_done)

    sub.add_parser("sync").set_defaults(func=cmd_sync)
    args = ap.parse_args()
    args.full = getattr(args, "full", False)
    args.func(args)


if __name__ == "__main__":
    main()
