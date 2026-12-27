"""hua-seed token budget and usage tracker (stdlib only)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core import config

CST = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "data" / "usage.jsonl"


def _today() -> str:
    return datetime.now(CST).strftime("%Y-%m-%d")


def daily_limit() -> int:
    try:
        return int(config.load_config().get("budget", {}).get("daily_token_limit", 500000))
    except Exception:
        return 500000


def record(*, source: str, model: str, prompt_tokens: int = 0, completion_tokens: int = 0) -> None:
    total = int(prompt_tokens) + int(completion_tokens)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "ts": datetime.now(CST).isoformat(timespec="seconds"),
        "day": _today(),
        "source": source,
        "model": model,
        "prompt_tokens": int(prompt_tokens),
        "completion_tokens": int(completion_tokens),
        "total_tokens": total,
    }
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def today_tokens() -> int:
    if not LOG.exists():
        return 0
    day = _today()
    total = 0
    for line in LOG.read_text("utf-8", errors="ignore").splitlines():
        try:
            d = json.loads(line)
            if d.get("day") == day:
                total += int(d.get("total_tokens") or 0)
        except Exception:
            continue
    return total


def over_budget() -> bool:
    lim = daily_limit()
    return lim > 0 and today_tokens() >= lim
