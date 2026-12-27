"""hua-seed host-agnostic health check.

Verifies: config, SQLite WAL, core module imports, restrict.json mode,
daily token budget, and overdue tasks. Supports `--json` output.
"""
from __future__ import annotations

import argparse
import importlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path

from core import config, restrict, state_io, usagelog

ROOT = config.ROOT
DATA = config.data_dir()
MEM_DB = DATA / "memory.db"
GUARDIAN_DB = DATA / "guardian.db"

CORE_MODULES = (
    "core.config", "core.models", "core.state_io", "core.memdb", "core.netguard",
    "core.restrict", "core.memdomain", "core.factcheck", "core.usagelog",
    "core.tool_result", "core.schedule_time",
    "companion.memory", "companion.memory_reconsolidate", "companion.statuscheck",
    "companion.thinker", "companion.proactive", "companion.surf", "companion.guardian",
)


def _check_config():
    try:
        cfg = config.load_config()
        if not isinstance(cfg, dict):
            return False, "config.load_config() did not return a dict"
        name = str(cfg.get("agent_name") or "").strip()
        if not name:
            return False, "agent_name is empty"
        data = Path(cfg.get("paths", {}).get("data_dir") or "data")
        if data.is_absolute():
            return False, "paths.data_dir must be relative (got %s)" % data
        return True, "agent_name=%s; data_dir=%s" % (name, data)
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)


def _check_wal():
    try:
        conn = state_io.connect_sqlite(MEM_DB)
        mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        conn.close()
        return mode == "wal", "memory.db journal_mode=%s" % mode
    except Exception as e:
        return False, "failed to open memory.db: %s: %s" % (type(e).__name__, e)


def _check_imports():
    bad = []
    for name in CORE_MODULES:
        try:
            importlib.import_module(name)
        except Exception as e:
            bad.append("%s (%s: %s)" % (name, type(e).__name__, str(e)[:80]))
    return (not bad), ("imported %d core modules" % len(CORE_MODULES) if not bad else "; ".join(bad[:3]))


def _check_restrict():
    try:
        st = restrict.status()
        mode = st.get("mode")
        if mode not in getattr(restrict, "MODES", ("normal", "read_only", "restricted", "paused")):
            return False, "unknown mode: %r" % mode
        return True, "mode=%s; allow=%d" % (mode, len(st.get("allow") or []))
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)


def _check_budget():
    try:
        lim = usagelog.daily_limit()
        used = usagelog.today_tokens()
        if lim > 0 and used >= lim:
            return False, "today tokens %d / limit %d (over budget)" % (used, lim)
        return True, "today tokens %d / limit %s" % (used, lim if lim > 0 else "unlimited")
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)


def _check_tasks():
    try:
        if not GUARDIAN_DB.exists():
            return True, "no task DB yet"
        conn = state_io.connect_sqlite(GUARDIAN_DB)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT id, title, due_at, action, status FROM tasks WHERE status='pending'").fetchall()
        except sqlite3.OperationalError:
            rows = []
        finally:
            conn.close()
        now = datetime.now().astimezone()
        overdue = []
        for r in rows:
            try:
                due = datetime.fromisoformat(str(r["due_at"]))
                if due.tzinfo is None:
                    due = due.astimezone()
                if due < now and (now - due).total_seconds() > 3600:
                    overdue.append("#%s %s" % (r["id"], str(r["title"])[:30]))
            except Exception:
                continue
        if overdue:
            return False, "%d overdue task(s) >1h: %s" % (len(overdue), "; ".join(overdue[:3]))
        return True, "%d pending task(s), none overdue >1h" % len(rows)
    except Exception as e:
        return False, "task check failed: %s: %s" % (type(e).__name__, e)


def run_checks() -> list:
    return [
        ("Config", _check_config()),
        ("SQLite WAL", _check_wal()),
        ("Core Modules", _check_imports()),
        ("Restrict Mode", _check_restrict()),
        ("Token Budget", _check_budget()),
        ("Task Backlog", _check_tasks()),
    ]


def run() -> tuple:
    checks = run_checks()
    bad = [name for name, (ok, _) in checks if not ok]
    lines = ["%s %s: %s" % ("OK" if ok else "FAIL", name, detail) for name, (ok, detail) in checks]
    return (not bad), "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="hua-seed health check")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    checks = run_checks()
    ok = all(x[1][0] for x in checks)
    if a.json:
        print(json.dumps(
            {"ok": ok, "checks": [{"name": n, "ok": o, "detail": d} for n, (o, d) in checks]},
            ensure_ascii=False,
            indent=2,
        ))
    else:
        for n, (o, d) in checks:
            print("%s %s: %s" % ("PASS" if o else "FAIL", n, d))
        print("Health: %s" % ("ALL PASSED" if ok else "%d FAILED" % sum(1 for _n, (o, _d) in checks if not o)))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
