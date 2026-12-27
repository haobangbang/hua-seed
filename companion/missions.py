#!/usr/bin/env python3
"""hua-seed · Allowlisted background mission runner and report log.

- Runs only allowlisted jobs in `JOBS` (never arbitrary shell commands);
- Records every run into `data/reports.jsonl` (unread by default);
- Retries once on failure, then logs the real error;
- Can sync due board items into `guardian.db`.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
REPORTS = DATA / "reports.jsonl"
INBOX = DATA / "inbox.jsonl"
GUARDIAN_DB = DATA / "guardian.db"
BOARD_DB = DATA / "board.db"
CST = timezone(timedelta(hours=8))

TIMEOUTS = {"think": 180, "surf": 300, "health": 120}

JOB_LABEL = {
    "think": "Autonomous Reflection",
    "surf": "GitHub Surf",
    "health": "Health Check",
}

JOBS: dict[str, tuple[str, list[str], str]] = {
    "think": ("app.py", ["think"], "Generate proactive thoughts"),
    "surf": ("app.py", ["surf"], "Lightweight GitHub Trending surf (max 1/day)"),
    "health": ("app.py", ["health"], "System health check"),
}


def now_iso() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def _summary(text: str, limit: int = 90, prefer_last: bool = False) -> str:
    lines = [ln.strip(" ·-─") for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ""
    if prefer_last:
        line = next((ln for ln in reversed(lines[-5:]) if len(ln) >= 8), lines[-1])
        return line[:limit] + ("..." if len(line) > limit else "")
    line = next((ln for ln in lines[:5] if len(ln) >= 6), lines[-1])
    return line[:limit] + ("..." if len(line) > limit else "")


DAY_JOBS: set = set()


def _obs(status: str, job: str, output: str, origin: str = "schedule") -> None:
    try:
        from core import obs
        obs.record(
            "task_result",
            action_id=obs.new_action_id(),
            trigger="task",
            origin=origin,
            business_status=status,
            action=job,
            observation_status="ok" if status == "completed" else "failed",
            extra={"summary": (output or "").strip().splitlines()[-1][:120] if output else ""},
        )
    except Exception:
        pass


def run_job(name: str, attempts: int = 2, day: str = "") -> tuple[str, str, str]:
    """Run an allowlisted job with one automatic retry. Returns `(status, summary, output)`."""
    if name not in JOBS:
        return "failed", f"unknown job: {name}", f"available jobs: {', '.join(sorted(JOBS))}"
    script, extra, _ = JOBS[name]
    extra = list(extra)
    if day and name in DAY_JOBS:
        extra += ["--day", day]
    last_err = ""
    for _attempt in range(1, attempts + 1):
        cmd = [sys.executable, str(ROOT / script)] + extra
        try:
            r = subprocess.run(
                cmd, cwd=ROOT, capture_output=True, text=True,
                timeout=int(TIMEOUTS.get(name, 300)),
            )
            out = (r.stdout or "").strip()
            err = (r.stderr or "").strip()
            if r.returncode == 0:
                _obs("completed", name, out or err)
                return "ok", _summary(out or err, prefer_last=name in ("archive_day",)), out or err
            last_err = (err or out or f"exit code {r.returncode}").strip()
        except Exception as e:  # noqa: BLE001
            last_err = f"{type(e).__name__}: {e}"
    tail = last_err.splitlines()[-1][:200] if last_err else "unknown error"
    _obs("failed", name, last_err)
    return "failed", f"failed: {tail}", last_err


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


def add_report(job: str, status: str, summary: str, output: str, task_id: int | None = None):
    if "QUIET" in str(output or "") or not (summary or "").strip():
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
    DATA.mkdir(parents=True, exist_ok=True)
    text = text.replace(str(ROOT), "~").replace(str(ROOT.parent), "~")
    rec = {"ts": now_iso(), "text": text, "kind": kind}
    with INBOX.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def run_and_report(job: str, task_id: int | None = None, inbox: bool = True, day: str = "") -> tuple[str, str]:
    status, summary, output = run_job(job, day=day)
    if "QUIET" in (output or ""):
        return "ok", ""
    add_report(job, status, summary, output, task_id)
    if inbox:
        prefix = "[bg] " if status == "ok" else "[bg failed] "
        append_inbox(f"{prefix}{JOB_LABEL.get(job, job)}: {summary}")
    return status, summary


def run_batch(jobs: list[str], task_id: int | None = None) -> tuple[str, str]:
    """Run multiple allowlisted jobs concurrently and emit one consolidated report."""
    from concurrent.futures import ThreadPoolExecutor
    jobs = jobs[:5]
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        results = list(pool.map(lambda j: (j,) + run_job(j), jobs))
    ok = [r for r in results if r[1] == "ok"]
    bad = [r for r in results if r[1] != "ok"]
    status = "ok" if not bad else ("partial" if ok else "failed")
    head = f"{len(ok)} succeeded" + (f", {len(bad)} failed" if bad else "")
    detail = "; ".join(f"{JOB_LABEL.get(j, j)}: {summary}" for j, _, summary, _ in results)
    output = "\n\n".join(f"## {JOB_LABEL.get(j, j)} · {st}\n{o}" for j, st, _, o in results)
    add_report("batch:" + ",".join(jobs), status, f"{head}. {detail}"[:180], output, task_id)
    append_inbox(f"[bg] {head}. {detail}"[:180])
    return status, f"{head}. {detail}"


def unread_count() -> int:
    return sum(1 for r in load_reports() if not r.get("read"))


def cmd_jobs(args: argparse.Namespace) -> None:
    print("Available jobs:")
    for name, (_, _, desc) in sorted(JOBS.items()):
        print(f"  {name:<8} {desc}")


def cmd_run(args: argparse.Namespace) -> None:
    status, summary, output = run_job(args.job)
    if "QUIET" in (output or ""):
        return
    rec = add_report(args.job, status, summary, output)
    if rec is None:
        return
    print(f"[{rec['id']}] {args.job} · {status} · {summary}")
    if args.verbose and output:
        print("-" * 40)
        print(output)


def cmd_batch(args: argparse.Namespace) -> None:
    status, summary = run_batch(args.jobs)
    print(f"{status}: {summary}")


def cmd_report(args: argparse.Namespace) -> None:
    rows = load_reports()
    if not args.all:
        rows = [r for r in rows if not r.get("read")]
    if not rows:
        print("No unread reports." if not args.all else "No reports yet.")
        return
    for r in rows[::-1]:
        mark = "*" if not r.get("read") else "o"
        print(f"{mark} [{r['id']}] {r['ts'][5:16]} · {r['job']} · {r['status']}")
        print(f"    {r['summary']}")
    if not args.all:
        print("\n(Read full output: missions.py read <id>)")


def _mark(args: argparse.Namespace) -> None:
    rows = load_reports()
    hit = next((r for r in rows if r["id"] == args.id), None)
    if not hit:
        raise SystemExit(f"Report #{args.id} not found.")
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
    """Queue board items with `due_at` + `job` into `guardian.db`."""
    if not BOARD_DB.exists():
        print("Board DB not initialized. Run board.py init first.")
        return
    b = sqlite3.connect(BOARD_DB)
    b.row_factory = sqlite3.Row
    cols = [r[1] for r in b.execute("PRAGMA table_info(items)")]
    missing = [c for c in ("due_at", "job", "guardian_task") if c not in cols]
    if missing:
        print(f"Board missing columns: {', '.join(missing)} (run board.py init to migrate)")
        b.close()
        return
    due = b.execute(
        "SELECT * FROM items WHERE status!='done' AND job!='' AND due_at!='' AND guardian_task=0"
    ).fetchall()
    if not due:
        b.close()
        print("No items to schedule.")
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
            "INSERT INTO tasks(created_at, title, due_at, status, note, action, payload) VALUES (?,?,?,?,?,?,?)",
            (now_iso(), it["title"], it["due_at"], "pending", it["note"], "job", it["job"]),
        )
        b.execute("UPDATE items SET guardian_task=? WHERE id=?", (cur.lastrowid, it["id"]))
        n += 1
    g.commit()
    b.commit()
    g.close()
    b.close()
    print(f"Scheduled {n} board item(s) into guardian.")


def main() -> None:
    ap = argparse.ArgumentParser(description="hua-seed · Allowlisted Mission Runner")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("jobs").set_defaults(func=cmd_jobs)

    r = sub.add_parser("run")
    r.add_argument("job", choices=sorted(JOBS))
    r.add_argument("-v", "--verbose", action="store_true")
    r.set_defaults(func=cmd_run)

    b = sub.add_parser("batch", help="Run multiple jobs concurrently")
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
