#!/usr/bin/env python3
"""Weekly zero-token memory reconsolidation (inspired by REALM + TRUSTMEM).

Single-transaction WAL maintenance:
1. Reversible cold-fragment archival:
   - Targets fragments older than `days` (default 30), `importance <= 2`, non-`core`,
     zero recall count, and not containing any protected keyword;
   - Moves rows into `memories_archived` (capped at `weekly_cap`), restorable via `restore_archived(id)`.
2. Near-duplicate consolidation:
   - Compares active memories within the same `kind` and `domain` via 2-gram Dice (>= `min_sim`);
   - Skips `open` conflict pairs and never auto-merges two `core` memories;
   - Flattens chained merges (`A -> B -> C`), maintains `span:YYYY-MM-DD~YYYY-MM-DD` tags,
     and accumulates `recall_stats`.
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from core import state_io

ROOT = Path(__file__).resolve().parent.parent
DB = Path(os.environ.get("HS_DB") or (ROOT / "data" / "memory.db"))
CST = timezone(timedelta(hours=8))

ARCHIVABLE_KINDS = ("fact", "event", "compact", "note")

PROTECTED_WORDS = (
    "答应", "约定", "承诺", "生日", "规矩", "口令", "密码", "提醒", "别忘",
    "记得", "喜欢", "不喜欢", "爱吃", "不吃", "忌口", "过敏", "吃药", "医院", "手术",
    "名字", "项目", "合同", "妈", "爸", "老婆", "孩子", "猫", "狗",
    "promise", "birthday", "allergy", "medication", "hospital", "password", "family",
)

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")
_SPAN_TAG_RE = re.compile(r"^span:(\d{4}-\d{2}-\d{2})~(\d{4}-\d{2}-\d{2})$")


def grams(s: str) -> Set[str]:
    cleaned = re.sub(r"[^\u4e00-\u9fffa-zA-Z0-9]", "", str(s or ""))
    if not cleaned:
        return set()
    if len(cleaned) == 1:
        return {cleaned}
    return {cleaned} | {cleaned[i:i + 2] for i in range(len(cleaned) - 1)}


def dice(a: str, b: str) -> float:
    ga, gb = grams(a), grams(b)
    if not ga or not gb:
        return 0.0
    return 2.0 * len(ga & gb) / (len(ga) + len(gb))


def _open_db(db_path: Optional[Path] = None, readonly: bool = False) -> sqlite3.Connection:
    target = Path(db_path) if db_path is not None else DB
    if readonly and target.exists():
        conn = sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, timeout=10.0, isolation_level=None)
    state_io.enable_wal(conn, timeout_ms=5000, strict=True)
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_aux_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS recall_stats("
        "mid INTEGER PRIMARY KEY, n INTEGER NOT NULL DEFAULT 0, last TEXT NOT NULL DEFAULT '')"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS conflicts("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, "
        "a_id INTEGER NOT NULL, b_id INTEGER NOT NULL, similarity REAL NOT NULL, "
        "status TEXT NOT NULL DEFAULT 'open', note TEXT NOT NULL DEFAULT '')"
    )
    conn.execute("CREATE TABLE IF NOT EXISTS memories_archived AS SELECT * FROM memories WHERE 0")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(memories_archived)").fetchall()}
    if "archived_at" not in cols:
        conn.execute("ALTER TABLE memories_archived ADD COLUMN archived_at TEXT")
    if "archived_reason" not in cols:
        conn.execute("ALTER TABLE memories_archived ADD COLUMN archived_reason TEXT")


def _extract_date(ts: str) -> str:
    m = _DATE_RE.match(str(ts or "").strip())
    return m.group(0) if m else ""


def _merge_span_tags(raw_tags: str, dates: List[str]) -> str:
    valid_dates = [d for d in dates if _DATE_RE.match(d)]
    parts = [t.strip() for t in str(raw_tags or "").split(",") if t.strip()]
    kept_parts: List[str] = []
    for p in parts:
        m = _SPAN_TAG_RE.match(p)
        if m:
            valid_dates.extend([m.group(1), m.group(2)])
        else:
            if p not in kept_parts:
                kept_parts.append(p)
    if valid_dates:
        lo, hi = min(valid_dates), max(valid_dates)
        if lo < hi:
            kept_parts.append("span:%s~%s" % (lo, hi))
    return ",".join(kept_parts)


def reconsolidate(
    db_path: Optional[Path] = None,
    now_dt: Optional[datetime] = None,
    dry_run: bool = True,
    days: int = 30,
    max_importance: int = 2,
    min_sim: float = 0.55,
    weekly_cap: int = 30,
) -> Dict[str, Any]:
    """Run one weekly memory reconsolidation pass and return structured stats."""
    now = now_dt or datetime.now(CST)
    if now.tzinfo is None:
        now = now.replace(tzinfo=CST)
    now_str = now.isoformat(timespec="seconds")
    cutoff_date = (now - timedelta(days=max(1, int(days)))).strftime("%Y-%m-%d")

    target = Path(db_path) if db_path is not None else DB
    if dry_run and not target.exists():
        return {"archived": [], "merged": [], "dry_run": True}
    conn = _open_db(db_path, readonly=dry_run)
    try:
        mem_tables = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "memories" not in mem_tables:
            return {"archived": [], "merged": [], "dry_run": dry_run}

        if not dry_run:
            _ensure_aux_tables(conn)
            mem_tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
        has_recall_stats = "recall_stats" in mem_tables
        has_conflicts = "conflicts" in mem_tables
        mem_cols = {r[1] for r in conn.execute("PRAGMA table_info(memories)").fetchall()}
        has_layer = "layer" in mem_cols
        has_domain = "domain" in mem_cols
        has_tags = "tags" in mem_cols

        if not dry_run:
            conn.execute("BEGIN IMMEDIATE")
        try:
            placeholders = ",".join("?" * len(ARCHIVABLE_KINDS))
            layer_cond = "AND COALESCE(m.layer, 'long') <> 'core'" if has_layer else ""
            rs_join = "LEFT JOIN recall_stats rs ON rs.mid = m.id" if has_recall_stats else ""
            rs_sel = "COALESCE(rs.n, 0) AS recalls" if has_recall_stats else "0 AS recalls"
            rs_cond = "AND COALESCE(rs.n, 0) = 0" if has_recall_stats else ""
            rows = conn.execute(
                f"SELECT m.*, {rs_sel} "
                f"FROM memories m {rs_join} "
                f"WHERE m.merged_into IS NULL "
                f"  AND m.kind IN ({placeholders}) "
                f"  AND m.importance <= ? "
                f"  AND substr(m.created_at, 1, 10) <= ? "
                f"  {rs_cond} "
                f"  {layer_cond} "
                f"ORDER BY m.importance ASC, m.created_at ASC, m.id ASC",
                ARCHIVABLE_KINDS + (int(max_importance), cutoff_date),
            ).fetchall()

            cold_candidates: List[Dict[str, Any]] = []
            for r in rows:
                txt = str(r["text"] or "").strip()
                low = txt.lower()
                if any(w in low for w in PROTECTED_WORDS):
                    continue
                cold_candidates.append(dict(r))
                if len(cold_candidates) >= max(1, int(weekly_cap)):
                    break

            arch_cols = (
                [r[1] for r in conn.execute("PRAGMA table_info(memories_archived)").fetchall()]
                if not dry_run else []
            )
            archived_out: List[Dict[str, Any]] = []
            for cand in cold_candidates:
                archived_out.append({
                    "id": cand["id"],
                    "created_at": cand["created_at"],
                    "kind": cand["kind"],
                    "importance": cand["importance"],
                    "text": cand["text"],
                })
                if not dry_run:
                    vals = {
                        k: cand[k]
                        for k in cand.keys()
                        if k in arch_cols and k not in ("archived_at", "archived_reason", "recalls")
                    }
                    vals["archived_at"] = now_str
                    vals["archived_reason"] = "weekly_cold_archive:%dd" % int(days)
                    keys = list(vals.keys())
                    conn.execute("DELETE FROM memories_archived WHERE id=?", (cand["id"],))
                    conn.execute(
                        "INSERT INTO memories_archived(%s) VALUES(%s)"
                        % (",".join(keys), ",".join("?" * len(keys))),
                        [vals[k] for k in keys],
                    )
                    conn.execute("DELETE FROM memories WHERE id=?", (cand["id"],))

            archived_ids = {x["id"] for x in archived_out}
            open_conflicts: Set[Tuple[int, int]] = set()
            if has_conflicts:
                for cr in conn.execute("SELECT a_id, b_id FROM conflicts WHERE status='open'").fetchall():
                    a_id, b_id = int(cr[0]), int(cr[1])
                    open_conflicts.add((min(a_id, b_id), max(a_id, b_id)))

            active_rs_sel = (
                "COALESCE(rs.n, 0) AS recalls, COALESCE(rs.last, '') AS last_recall"
                if has_recall_stats else "0 AS recalls, '' AS last_recall"
            )
            active_rows = [
                dict(r)
                for r in conn.execute(
                    f"SELECT m.*, {active_rs_sel} "
                    f"FROM memories m {rs_join} "
                    f"WHERE m.merged_into IS NULL ORDER BY m.id ASC"
                ).fetchall()
                if r["id"] not in archived_ids
            ]

            members: Dict[int, Set[int]] = {int(r["id"]): {int(r["id"])} for r in active_rows}
            dropped_ids: Set[int] = set()
            merged_out: List[Dict[str, Any]] = []
            for i, a in enumerate(active_rows):
                if a["id"] in dropped_ids:
                    continue
                for b in active_rows[i + 1:]:
                    if b["id"] in dropped_ids or a["id"] in dropped_ids:
                        continue
                    if a.get("kind") != b.get("kind"):
                        continue
                    dom_a = (a.get("domain") or "relation") if has_domain else "relation"
                    dom_b = (b.get("domain") or "relation") if has_domain else "relation"
                    if dom_a != dom_b:
                        continue
                    mem_a = members[int(a["id"])]
                    mem_b = members[int(b["id"])]
                    if any((min(x, y), max(x, y)) in open_conflicts for x in mem_a for y in mem_b):
                        continue
                    core_a = (a.get("layer") == "core") if has_layer else False
                    core_b = (b.get("layer") == "core") if has_layer else False
                    if core_a and core_b:
                        continue
                    sim = dice(a.get("text") or "", b.get("text") or "")
                    if sim < float(min_sim):
                        continue

                    rank_a = (1 if core_a else 0, int(a["recalls"]), int(a["importance"]), len(str(a["text"] or "")), int(a["id"]))
                    rank_b = (1 if core_b else 0, int(b["recalls"]), int(b["importance"]), len(str(b["text"] or "")), int(b["id"]))
                    keep, drop = (a, b) if rank_a >= rank_b else (b, a)

                    old_tags = str(keep.get("tags") or "")
                    drop_tags = str(drop.get("tags") or "")
                    new_tags = _merge_span_tags(
                        old_tags,
                        [
                            _extract_date(keep.get("created_at") or ""),
                            _extract_date(drop.get("created_at") or ""),
                        ] + (
                            [m.group(1) for m in [_SPAN_TAG_RE.match(p.strip()) for p in drop_tags.split(",")] if m]
                            + [m.group(2) for m in [_SPAN_TAG_RE.match(p.strip()) for p in drop_tags.split(",")] if m]
                        ),
                    )
                    total_recalls = int(keep["recalls"]) + int(drop["recalls"])
                    latest_recall = max(str(keep.get("last_recall") or ""), str(drop.get("last_recall") or ""))

                    keep["tags"] = new_tags
                    keep["recalls"] = total_recalls
                    keep["last_recall"] = latest_recall
                    members[int(keep["id"])] |= members[int(drop["id"])]
                    dropped_ids.add(int(drop["id"]))

                    merged_out.append({
                        "keep_id": int(keep["id"]),
                        "drop_id": int(drop["id"]),
                        "similarity": round(sim, 3),
                        "tags": new_tags,
                        "keep_text": str(keep["text"] or "")[:60],
                        "drop_text": str(drop["text"] or "")[:60],
                    })
                    if not dry_run:
                        conn.execute(
                            "UPDATE memories SET merged_into=? WHERE id=? OR merged_into=?",
                            (keep["id"], drop["id"], drop["id"]),
                        )
                        if has_tags and new_tags != old_tags:
                            conn.execute("UPDATE memories SET tags=? WHERE id=?", (new_tags, keep["id"]))
                        if total_recalls > 0:
                            conn.execute(
                                "INSERT INTO recall_stats(mid, n, last) VALUES(?,?,?) "
                                "ON CONFLICT(mid) DO UPDATE SET n=excluded.n, last=excluded.last",
                                (keep["id"], total_recalls, latest_recall),
                            )
                            conn.execute("DELETE FROM recall_stats WHERE mid=?", (drop["id"],))

            if not dry_run:
                conn.execute("COMMIT")
            return {"archived": archived_out, "merged": merged_out, "dry_run": dry_run}
        except Exception:
            if not dry_run:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            raise
    finally:
        conn.close()


def restore_archived(mid: int, db_path: Optional[Path] = None) -> bool:
    """Restore an archived memory row from `memories_archived` back into `memories`."""
    conn = _open_db(db_path, readonly=False)
    try:
        _ensure_aux_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute("SELECT * FROM memories_archived WHERE id=?", (int(mid),)).fetchone()
            if not row:
                conn.execute("ROLLBACK")
                return False
            mem_cols = [r[1] for r in conn.execute("PRAGMA table_info(memories)").fetchall()]
            vals = {k: row[k] for k in row.keys() if k in mem_cols}
            keys = list(vals.keys())
            if conn.execute("SELECT 1 FROM memories WHERE id=?", (int(mid),)).fetchone():
                conn.execute("DELETE FROM memories WHERE id=?", (int(mid),))
            conn.execute(
                "INSERT INTO memories(%s) VALUES(%s)"
                % (",".join(keys), ",".join("?" * len(keys))),
                [vals[k] for k in keys],
            )
            conn.execute("DELETE FROM memories_archived WHERE id=?", (int(mid),))
            conn.execute("COMMIT")
            return True
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
    finally:
        conn.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="hua-seed weekly memory reconsolidation")
    ap.add_argument("--apply", action="store_true", help="Commit changes (default is read-only dry-run)")
    ap.add_argument("--days", type=int, default=30, help="Cold-fragment age threshold in days")
    ap.add_argument("--restore", type=int, default=0, help="Restore an archived memory by ID")
    a = ap.parse_args(argv)
    if a.restore:
        ok = restore_archived(a.restore)
        print(f"Restore #{a.restore}: {'ok' if ok else 'not found'}")
        return 0 if ok else 1
    res = reconsolidate(dry_run=not a.apply, days=a.days)
    tag = "dry-run" if res["dry_run"] else "applied"
    print(f"Reconsolidation [{tag}]: archived={len(res['archived'])}, merged={len(res['merged'])}.")
    for x in res["archived"][:10]:
        print(f"  [archive] #{x['id']} ({x['kind']}/imp={x['importance']}) {str(x['text'])[:60]}")
    for m in res["merged"][:10]:
        print(f"  [merge]   #{m['drop_id']} -> #{m['keep_id']} (sim={m['similarity']}) {m['keep_text']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
