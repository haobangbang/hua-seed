"""hua-seed（花种）通用静默体检。

检查：配置、SQLite WAL、核心模块导入、restrict.json 模式、Token 预算、任务积压。
不含任何即时通讯插件 / 语音 / 特定宿主检查；`--json` 输出机器可读结果。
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
            return False, "config.load_config() 没返回对象"
        name = str(cfg.get("agent_name") or "").strip()
        if not name:
            return False, "agent_name 为空"
        data = Path(cfg.get("paths", {}).get("data_dir") or "data")
        if data.is_absolute():
            return False, "paths.data_dir 必须是相对路径（当前：%s）" % data
        return True, "agent_name=%s；data_dir=%s" % (name, data)
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)


def _check_wal():
    try:
        conn = state_io.connect_sqlite(MEM_DB)
        mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        conn.close()
        return mode == "wal", "memory.db journal_mode=%s" % mode
    except Exception as e:
        return False, "memory.db 打开失败：%s: %s" % (type(e).__name__, e)


def _check_imports():
    bad = []
    for name in CORE_MODULES:
        try:
            importlib.import_module(name)
        except Exception as e:
            bad.append("%s（%s: %s）" % (name, type(e).__name__, str(e)[:80]))
    return (not bad), ("导入 %d 个核心模块" % len(CORE_MODULES) if not bad else "；".join(bad[:3]))


def _check_restrict():
    try:
        st = restrict.status()
        mode = st.get("mode")
        if mode not in getattr(restrict, "MODES", ("normal", "read_only", "restricted", "paused")):
            return False, "未知运行模式：%r" % mode
        return True, "mode=%s；allow=%d 项" % (mode, len(st.get("allow") or []))
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)


def _check_budget():
    try:
        lim = usagelog.daily_limit()
        used = usagelog.today_tokens()
        if lim > 0 and used >= lim:
            return False, "今日 tokens %d / 上限 %d（已超预算）" % (used, lim)
        return True, "今日 tokens %d / 上限 %s" % (used, lim if lim > 0 else "不限")
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)


def _check_tasks():
    try:
        if not GUARDIAN_DB.exists():
            return True, "暂无任务库"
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
            return False, "过期未执行的待办 %d 条：%s" % (len(overdue), "；".join(overdue[:3]))
        return True, "待办 %d 条，无超过 1 小时的过期任务" % len(rows)
    except Exception as e:
        return False, "任务体检失败：%s: %s" % (type(e).__name__, e)


def run_checks() -> list:
    return [
        ("配置", _check_config()),
        ("SQLite WAL", _check_wal()),
        ("核心模块", _check_imports()),
        ("运行模式", _check_restrict()),
        ("Token 预算", _check_budget()),
        ("任务积压", _check_tasks()),
    ]


def run() -> tuple:
    checks = run_checks()
    bad = [name for name, (ok, _) in checks if not ok]
    lines = ["%s %s：%s" % ("✅" if ok else "❌", name, detail) for name, (ok, detail) in checks]
    return (not bad), "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="hua-seed 通用体检")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    checks = run_checks()
    ok = all(x[1][0] for x in checks)
    if a.json:
        print(json.dumps({"ok": ok, "checks": [{"name": n, "ok": o, "detail": d} for n, (o, d) in checks]},
                         ensure_ascii=False, indent=2))
    else:
        for n, (o, d) in checks:
            print("%s %s：%s" % ("✅" if o else "❌", n, d))
        print("体检：%s" % ("全过" if ok else "有 %d 项红的" % sum(1 for _n, (o, _d) in checks if not o)))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
