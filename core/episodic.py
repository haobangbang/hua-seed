#!/usr/bin/env python3
"""hua-seed · Unified Episodic Buffer.

Keeps tool actions, autonomous tasks, reading progress, and proactive messages
in a shared daily episodic stream so chat and reflection stay grounded.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from core import state_io

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CST = timezone(timedelta(hours=8))


def _today_file(day: Optional[str] = None) -> Path:
    d = day or datetime.now(CST).strftime("%Y-%m-%d")
    return DATA / f"episodic-{d}.jsonl"


def record(kind: str, summary: str, detail: str = "") -> None:
    """Append an episodic event safely under a cross-process file lock."""
    text = " ".join((summary or "").split()).strip()
    if not text:
        return
    now = datetime.now(CST)
    item = {
        "ts": now.strftime("%H:%M"),
        "iso": now.isoformat(timespec="seconds"),
        "kind": str(kind or "event"),
        "summary": text[:160],
    }
    if detail:
        item["detail"] = " ".join(detail.split())[:200]
    f = _today_file(now.strftime("%Y-%m-%d"))
    try:
        with state_io.file_lock(f):
            f.parent.mkdir(parents=True, exist_ok=True)
            with f.open("a", encoding="utf-8") as fp:
                fp.write(json.dumps(item, ensure_ascii=False) + "\n")
    except Exception:
        pass


def recent(limit: int = 8, day: Optional[str] = None) -> list:
    """Return the most recent N episodic events for a given day."""
    f = _today_file(day)
    if not f.exists():
        return []
    out = []
    try:
        lines = f.read_text("utf-8", errors="ignore").splitlines()[-max(1, limit * 2):]
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:
                continue
    except Exception:
        return []
    return out[-limit:]


def recent_block(limit: int = 6) -> str:
    """Format recent episodic events as a prompt section."""
    items = recent(limit)
    if not items:
        return ""
    lines = [f"- [{it.get('ts', '')}] {it.get('summary', '')}" for it in items if it.get("summary")]
    if not lines:
        return ""
    return "\n\n[Actions Taken Today (Verified Evidence)]\n" + "\n".join(lines)
