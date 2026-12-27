"""hua-seed（花种）主动发言门槛与留痕模块。

三道硬门槛（任一不过都不打扰）：
1. 安静时段不发（默认 23:00–08:00，可在 config.yaml 调整）；
2. 每日主动发言不超过上限（默认 3 条）；
3. 两次发言至少间隔最小冷却时间（默认 3 小时）；
另：命中 `core.memdomain.system_hit()` 的运维/代码念头会被过滤，并记录到
`data/thoughts_filtered.jsonl`（带命中词与去重），不再静默吞掉。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Tuple

from core import config, episodic, memdomain, state_io, usagelog
from core.adapters import notifier

CST = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parent.parent
THOUGHTS = ROOT / "data" / "thoughts.jsonl"
FILTERED = ROOT / "data" / "thoughts_filtered.jsonl"
STATE = ROOT / "data" / "proactive.json"
SENT = ROOT / "data" / "proactive_sent.json"

MIN_IMPORTANCE = 3


def _now() -> datetime:
    return datetime.now(CST)


def _cfg() -> dict:
    return config.load_config().get("proactive") or {}


def _load(path: Path, default):
    try:
        return json.loads(path.read_text("utf-8"))
    except Exception:
        return default


def _log_filtered(why: str, thought: dict, hit: str = "") -> None:
    text = str(thought.get("text") or "")
    try:
        if FILTERED.exists():
            for line in FILTERED.read_text("utf-8", errors="ignore").splitlines()[-300:]:
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                if d.get("why") == why and d.get("text") == text and d.get("hit", "") == hit:
                    return
        FILTERED.parent.mkdir(parents=True, exist_ok=True)
        with FILTERED.open("a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {"ts": _now().isoformat(timespec="seconds"), "why": why, "hit": hit, "text": text},
                    ensure_ascii=False,
                )
                + "\n"
            )
    except Exception:
        pass


def can_speak() -> Tuple[bool, str]:
    c = _cfg()
    quiet = c.get("quiet_hours") or [23, 8]
    q_start, q_end = int(quiet[0]), int(quiet[1])
    hour = _now().hour
    in_quiet = (hour >= q_start or hour < q_end) if q_start > q_end else (q_start <= hour < q_end)
    if in_quiet:
        return False, f"安静时段（{q_start:02d}:00–{q_end:02d}:00）"
    if usagelog.over_budget():
        return False, "已超今日 Token 预算"
    st = _load(STATE, {})
    today = _now().strftime("%Y-%m-%d")
    day_max = int(c.get("day_max", 3))
    count = int(st.get("count", 0)) if st.get("day") == today else 0
    if count >= day_max:
        return False, f"今天已主动说了 {count}/{day_max} 条"
    min_gap = int(c.get("min_gap_seconds", 10800))
    last = float(st.get("last", 0) or 0)
    if last and (_now().timestamp() - last) < min_gap:
        return False, "距离上次主动发言未满冷却间隔"
    return True, "可以说"


def pending() -> List[Dict[str, object]]:
    if not THOUGHTS.exists():
        return []
    c = _cfg()
    max_age = int(c.get("max_age_seconds", 2700))
    sent_texts = set(_load(SENT, []))
    now_ts = _now().timestamp()
    out: List[Dict[str, object]] = []
    for line in THOUGHTS.read_text("utf-8", errors="ignore").splitlines():
        try:
            t = json.loads(line)
        except Exception:
            continue
        text = str(t.get("text") or "").strip()
        if not text or text in sent_texts:
            continue
        if int(t.get("importance", 3)) < MIN_IMPORTANCE:
            continue
        try:
            ts = datetime.fromisoformat(str(t.get("ts") or "")).timestamp()
        except Exception:
            continue
        expired = (now_ts - ts) > max_age
        hit = memdomain.system_hit(text)
        if hit:
            if not expired:
                _log_filtered("system_domain", t, hit)
            continue
        if expired:
            continue
        out.append(t)
    out.sort(key=lambda x: str(x.get("ts") or ""), reverse=True)
    return out


def speak(text: str) -> str:
    ok, detail = notifier.send(text, channel="proactive")
    if not ok:
        return f"未发出：{detail}"
    today = _now().strftime("%Y-%m-%d")
    with state_io.file_lock(STATE):
        st = _load(STATE, {})
        count = int(st.get("count", 0)) if st.get("day") == today else 0
        state_io.atomic_write_json(STATE, {"day": today, "count": count + 1, "last": time.time()})
        sent = list(_load(SENT, []))
        if text not in sent:
            sent.append(text)
        state_io.atomic_write_json(SENT, sent[-200:])
    try:
        episodic.record("proactive", "主动发了一条消息：" + text[:60])
    except Exception:
        pass
    return f"已发出（{detail}）：{text[:60]}"


def tick() -> str:
    ok, why = can_speak()
    if not ok:
        return "不说：" + why
    cands = pending()
    if not cands:
        return "没有值得说的念头"
    from companion import statuscheck
    for cand in cands:
        text = str(cand.get("text") or "").strip()
        if not text:
            continue
        hit = statuscheck.contradicted(text)
        if hit:
            _log_filtered("stale_claim", cand, hit[:80])
            continue
        return speak(text)
    return "没有值得说的念头"
