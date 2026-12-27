#!/usr/bin/env python3
"""Reversible smalltalk decay (disabled by default via `data/decay.json`).

Moves old, short, low-importance smalltalk fragments into `memories_archived`
(never hard-deleted; restorable anytime). Capped at `daily_cap` rows/day.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "memory.db"
CFG = ROOT / "data" / "decay.json"

DEFAULT = {
    "enabled": False, "days": 30, "max_importance": 2, "max_chars": 80,
    "daily_cap": 5, "kinds": ["event", "fact"],
}

PROTECTED = (
    "答应", "约定", "承诺", "生日", "规矩", "口令", "密码", "提醒", "别忘",
    "记得", "喜欢", "不喜欢", "爱吃", "过敏", "吃药", "医院", "手术",
    "名字", "项目", "工作", "合同", "妈", "爸", "老婆", "孩子", "猫", "狗", "书", "章",
    "promise", "birthday", "allergy", "medication", "hospital", "password", "family",
)


def load_cfg() -> dict:
    try:
        d = json.loads(CFG.read_text("utf-8"))
    except Exception:
        d = {}
    out = dict(DEFAULT)
    out.update(d or {})
    return out


def save_cfg(d: dict) -> None:
    CFG.write_text(json.dumps(d, ensure_ascii=False, indent=1), "utf-8")


def candidates(cfg: dict | None = None) -> list[dict]:
    cfg = cfg or load_cfg()
    days = int(cfg.get("days") or 30)
    cut = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    kinds = tuple(cfg.get("kinds") or ["event", "fact"])
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    rows = c.execute(
        "SELECT id, created_at, kind, importance, text, source FROM memories "
        "WHERE merged_into IS NULL AND kind IN (%s) AND importance <= ? AND created_at <= ?"
        % ",".join("?" * len(kinds)),
        kinds + (int(cfg.get("max_importance") or 2), cut),
    ).fetchall()
    c.close()
    out = []
    for r in rows:
        t = str(r["text"] or "")
        if len(t) > int(cfg.get("max_chars") or 80):
            continue
        if any(w in t.lower() for w in PROTECTED):
            continue
        out.append(dict(r))
    return out


def run(dry: bool = True) -> list[dict]:
    """Archive (or preview) eligible smalltalk fragments."""
    cfg = load_cfg()
    if not cfg.get("enabled") and not dry:
        print("Decay is disabled (data/decay.json enabled=false); no changes made.")
        return []
    todo = candidates(cfg)[: int(cfg.get("daily_cap") or 5)]
    if not todo:
        print("No eligible smalltalk memories to archive.")
        return []
    if dry:
        print("Dry-run: %d candidate(s) would be archived:" % len(todo))
        for r in todo:
            print("  #%s %s imp=%s %s" % (r["id"], r["created_at"][:10], r["importance"], str(r["text"])[:50].replace("\n", " ")))
        return todo
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    moved = []
    for r in todo:
        full = c.execute("SELECT * FROM memories WHERE id=?", (r["id"],)).fetchone()
        if not full:
            continue
        cols = [d[1] for d in c.execute("PRAGMA table_info(memories_archived)")]
        vals = {k: full[k] for k in full.keys() if k in cols and k not in ("archived_at", "archived_reason")}
        vals["archived_at"] = now
        vals["archived_reason"] = "decay:smalltalk:%dd" % int(load_cfg().get("days") or 30)
        keys = list(vals)
        c.execute(
            "INSERT OR REPLACE INTO memories_archived(%s) VALUES(%s)" % (",".join(keys), ",".join("?" * len(keys))),
            [vals[k] for k in keys],
        )
        c.execute("DELETE FROM memories WHERE id=?", (r["id"],))
        moved.append(r)
    c.commit()
    c.close()
    print("Archived %d memory row(s) into memories_archived:" % len(moved))
    for r in moved:
        print("  #%s %s" % (r["id"], str(r["text"])[:50].replace("\n", " ")))
    return moved


def stats() -> None:
    cfg = load_cfg()
    c = sqlite3.connect(DB)
    total = c.execute("SELECT COUNT(*) FROM memories WHERE merged_into IS NULL").fetchone()[0]
    arch = c.execute("SELECT COUNT(*) FROM memories_archived").fetchone()[0]
    c.close()
    cand = candidates(cfg)
    print(
        "Active: %d | Archived: %d | Eligible: %d (daily_cap=%d)"
        % (total, arch, len(cand), int(cfg.get("daily_cap") or 5))
    )
    print(
        "Enabled: %s | Days: %s | Max importance: %s"
        % (bool(cfg.get("enabled")), cfg.get("days"), cfg.get("max_importance"))
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="hua-seed smalltalk memory decay")
    ap.add_argument("--dry", action="store_true", help="Preview only (default)")
    ap.add_argument("--run", action="store_true", help="Execute archival")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--enable", action="store_true")
    ap.add_argument("--disable", action="store_true")
    a = ap.parse_args()
    if a.enable or a.disable:
        d = load_cfg()
        d["enabled"] = bool(a.enable)
        save_cfg(d)
        print("Decay %s." % ("enabled" if a.enable else "disabled"))
        return 0
    if a.stats:
        stats()
        return 0
    run(dry=not a.run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
