"""hua-seed（花种）长期记忆库（轻量 SQLite WAL 版）。

核心特性：
- 开启 WAL + busy_timeout（通过 `core.state_io`），并发安全；
- 尊重 `XH_MEM_SANDBOX=1` 测试沙箱隔离（通过 `core.memdb`）；
- 写入前自动走 `core.memdomain.classify()` 分域：
  `system`（工程运维/评审/代码日志）归档至 `data/system_events.jsonl`，永不污染关系记忆提示词；
- 内置纯标准库中文友好的关键词检索（不强依赖本地向量模型；若需向量检索可接入 `extras/embed_m3.py`）。
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

from core import memdb, memdomain, state_io

memdb.install()

CST = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parent.parent
DB = Path(os.environ.get("HS_DB") or (ROOT / "data" / "memory.db"))


def connect() -> sqlite3.Connection:
    conn = state_io.connect_sqlite(DB)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            text TEXT NOT NULL,
            kind TEXT DEFAULT 'note',
            importance INTEGER DEFAULT 3,
            source TEXT DEFAULT 'chat',
            domain TEXT DEFAULT 'relation',
            created_at TEXT NOT NULL,
            merged_into INTEGER
        )
        """
    )
    memdomain.ensure_column(conn)
    conn.commit()
    return conn


def remember(text: str, *, kind: str = "note", importance: int = 3, source: str = "chat") -> Dict[str, object]:
    """写入一条记忆，自动按 `memdomain` 分域防串味。"""
    clean = (text or "").strip()
    if not clean:
        return {"ok": False, "error": "记忆内容为空"}
    domain = memdomain.classify(clean, source)
    if domain == "system":
        memdomain.archive_system(clean, source=source)
        return {"ok": True, "domain": "system", "archived": True, "id": None}
    ts = datetime.now(CST).isoformat(timespec="seconds")
    imp = max(1, min(5, int(importance or 3)))
    conn = connect()
    try:
        cur = conn.execute(
            "INSERT INTO memories (text, kind, importance, source, domain, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (clean, kind, imp, source, "relation", ts),
        )
        conn.commit()
        return {"ok": True, "domain": "relation", "archived": False, "id": int(cur.lastrowid)}
    finally:
        conn.close()


def _score(query: str, text: str) -> float:
    """简单有效的中文/英文混合字面重合打分（零依赖）。"""
    q = (query or "").strip().lower()
    t = (text or "").lower()
    if not q or not t:
        return 0.0
    score = 0.0
    if q in t:
        score += 5.0
    tokens = [w for w in q.replace("，", " ").replace("。", " ").split() if w]
    for w in tokens:
        if w in t:
            score += 2.0
    # 2-gram 提升中文召回
    q_compact = "".join(ch for ch in q if ch.isalnum())
    if len(q_compact) >= 2:
        grams = {q_compact[i:i + 2] for i in range(len(q_compact) - 1)}
        hit = sum(1 for g in grams if g in t)
        score += hit / max(1, len(grams)) * 3.0
    return score


def search(query: str, limit: int = 8, *, include_system: bool = False) -> List[Dict[str, object]]:
    """检索记忆；默认严格排除 `domain='system'`。"""
    if not DB.exists():
        return []
    conn = connect()
    try:
        if include_system:
            rows = conn.execute(
                "SELECT id, text, kind, importance, source, domain, created_at FROM memories "
                "WHERE merged_into IS NULL ORDER BY importance DESC, id DESC LIMIT 400"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, text, kind, importance, source, domain, created_at FROM memories "
                "WHERE merged_into IS NULL AND coalesce(domain, 'relation') != 'system' "
                "ORDER BY importance DESC, id DESC LIMIT 400"
            ).fetchall()
    finally:
        conn.close()

    scored = []
    for r in rows:
        s = _score(query, r["text"])
        if not (query or "").strip() or s > 0:
            item = dict(r)
            item["score"] = round(s + int(r["importance"] or 0) * 0.1, 3)
            scored.append(item)
    scored.sort(key=lambda x: (-float(x["score"]), -int(x["id"])))
    return scored[:max(1, int(limit))]


def recent(limit: int = 10) -> List[Dict[str, object]]:
    return search("", limit=limit, include_system=False)
