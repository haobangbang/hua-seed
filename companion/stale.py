#!/usr/bin/env python3
"""stale.py -- Verify derived state claims (current reading chapter / current clock time).

Appends a short correction note if a reply reports stale chapter progress or a
clock time far from wall-clock reality. Disable with `XH_STALE_CHECK=0`.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
READING = ROOT / "data" / "reading.json"
LOG = ROOT / "data" / "claims_unverified.jsonl"

CHAPTER_RE = re.compile(r"(?:第\s*(\d{1,4})\s*章|\bchapter\s+(\d{1,4})\b)", re.I)
_CN = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}


def cn2int(x: str):
    x = str(x or "").strip()
    if not x:
        return None
    if x.isdigit():
        return int(x)
    if x == "十":
        return 10
    if x.startswith("十"):
        return 10 + _CN.get(x[1:2], 0)
    if "十" in x:
        a, b = x.split("十", 1)
        return _CN.get(a[:1], 0) * 10 + (_CN.get(b[:1], 0) if b else 0)
    return _CN.get(x[:1])


_CN_CHARS = "零一二三四五六七八九十两"
CLOCK_RE = re.compile(
    r"(?:现在|此刻|这会儿|这时候|都)\s*(?:是|已经|都|到|有|快)*\s*"
    r"(凌晨|早上|上午|中午|下午|傍晚|晚上)?\s*"
    r"([0-9]{1,2}|[%s]{1,3})\s*[点:：]\s*(半|[0-9]{1,2}|[%s]{1,2})?" % (_CN_CHARS, _CN_CHARS)
)
CLOCK_ASK = re.compile(r"(现在几点|几点了|什么时间了|\bwhat time is it\b)", re.I)

CHAPTER_GAP = 2
CLOCK_GAP_MIN = 30


def _enabled() -> bool:
    return os.environ.get("XH_STALE_CHECK") != "0"


def chapter_now() -> int:
    try:
        d = json.loads(READING.read_text("utf-8"))
        return int(d.get("verified_contiguous_chapter") or d.get("chapter") or 0)
    except Exception:
        return 0


def _hm(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def check(answer: str, now: datetime | None = None) -> str:
    """Return a correction note if stale state is detected, or empty string."""
    if not _enabled():
        return ""
    ans = str(answer or "")
    if not ans.strip():
        return ""
    now = now or datetime.now()
    notes = []

    ch = chapter_now()
    if ch:
        hit = [int(m[0] or m[1]) for m in CHAPTER_RE.findall(ans)]
        bad = [n for n in hit if abs(n - ch) > CHAPTER_GAP]
        if bad:
            notes.append("recorded reading progress is chapter %d, not chapter %d" % (ch, bad[0]))

    if CLOCK_ASK.search(ans):
        notes.append("current time is %s" % _hm(now))
    else:
        m = CLOCK_RE.search(ans)
        if m:
            part, said_h, said_m = m.group(1), m.group(2), m.group(3)
            hh = cn2int(said_h)
            mm = 30 if said_m == "半" else (cn2int(said_m) or 0)
            if hh is not None and part in ("下午", "傍晚", "晚上") and hh < 12:
                hh += 12
            elif hh is not None and part == "中午" and hh < 11:
                hh += 12
            if hh is not None and 0 <= hh <= 23 and 0 <= mm <= 59:
                said = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
                gap = abs((said - now).total_seconds()) / 60
                tol = 60 if "快" in (m.group(0) or "") else CLOCK_GAP_MIN
                if gap > tol:
                    notes.append("current time is %s, not '%s'" % (_hm(now), (m.group(0) or "").strip()))

    if not notes:
        return ""
    note = "(%s)" % "; ".join(notes)
    if os.environ.get("XH_NO_OBS") == "1" or os.environ.get("XH_SANDBOX") == "1":
        return note
    try:
        with LOG.open("a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {"ts": now.isoformat(timespec="seconds"), "said": ans[:120], "note": note, "reading_chapter": ch},
                    ensure_ascii=False,
                ) + "\n"
            )
    except Exception as e:
        try:
            import sys as _sys
            print("[stale] failed to write audit log (%s)" % str(e)[:80], file=_sys.stderr, flush=True)
        except Exception:
            pass
    return note


if __name__ == "__main__":
    import sys
    text = " ".join(sys.argv[1:]) or "Finished chapter 72."
    print("Check:", check(text) or "(clean)")
