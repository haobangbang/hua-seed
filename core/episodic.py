#!/usr/bin/env python3
"""hua-seed（花种） · 统一情景流（Episodic Buffer）。

解决“手和嘴看不见彼此”的问题：
主对话的工具动作、autonomy 的自主选择、reading 的读书进度、proactive 的主动发言，
统一以简短结构化事件记入当日情景流，供对话与思考共享。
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
    """记录一条情景事件（线程/进程安全追加）。"""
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
    """读取今天最近 N 条情景事件。"""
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
    """拼装进提示词的「你今天刚做过的事」块。"""
    items = recent(limit)
    if not items:
        return ""
    lines = [f"- [{it.get('ts', '')}] {it.get('summary', '')}" for it in items if it.get("summary")]
    if not lines:
        return ""
    return "\n\n【你今天刚做过的事（真实凭据，别把做过的说成没做）】\n" + "\n".join(lines)
