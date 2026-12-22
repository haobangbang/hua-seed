#!/usr/bin/env python3
"""stale.py —— 她报"第几章/现在几点"这种**派生状态**时，跟真值对一下（S7 第 3 条）。

问题：她的"读到第几章""现在几点"是从记忆和上下文里拼的，会报旧值
（10-28 就出现过"40 说成 33"）。

做法（按计划）：
- **不打断她说话**，在回话末尾补一句"（你手里记的是第 84 章，不是 72 章）"，让她自己改；
- 只看"当前事实"：带"现在/此刻/这会儿"的时间、和第 N 章；
- "你昨天快六点才吃饭"这种叙述不判错（没有"现在"，或明显是过去时间）。

回滚：环境变量 XH_STALE_CHECK=0。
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

CHAPTER_RE = re.compile(r"第\s*(\d{1,4})\s*章")
_CN = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
       "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def cn2int(x: str):
    """三 → 3、十二 → 12、二十 → 20、半 → None。"""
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
# 2026-10-30：原来只认阿拉伯数字，"现在是下午三点"这种整句抓不到——而那正是计划里的验收例子。
CLOCK_RE = re.compile(
    r"(?:现在|此刻|这会儿|这时候|都)\s*(?:是|已经|都|到|有|快)*\s*"
    r"(凌晨|早上|上午|中午|下午|傍晚|晚上)?\s*"
    r"([0-9]{1,2}|[%s]{1,3})\s*[点:：]\s*(半|[0-9]{1,2}|[%s]{1,2})?" % (_CN_CHARS, _CN_CHARS))
CLOCK_ASK = re.compile(r"(现在几点|几点了|什么时间了)")

CHAPTER_GAP = 2      # 差 2 章以内不算错
CLOCK_GAP_MIN = 30   # 时间差 30 分钟以内不算错


def _enabled() -> bool:
    return os.environ.get("XH_STALE_CHECK") != "0"


def chapter_now() -> int:
    try:
        d = json.loads(READING.read_text("utf-8"))
        # S5 之后优先用"连续验证过的章"，没有就退回 chapter
        return int(d.get("verified_contiguous_chapter") or d.get("chapter") or 0)
    except Exception:
        return 0


def _hm(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def check(answer: str, now: datetime | None = None) -> str:
    """返回该补的那句话（没有就空串）。"""
    if not _enabled():
        return ""
    ans = str(answer or "")
    if not ans.strip():
        return ""
    now = now or datetime.now()
    notes = []

    ch = chapter_now()
    if ch:
        hit = [int(m) for m in CHAPTER_RE.findall(ans)]
        bad = [n for n in hit if abs(n - ch) > CHAPTER_GAP]
        if bad:
            notes.append("你手里记的是第 %d 章，不是第 %d 章" % (ch, bad[0]))

    if CLOCK_ASK.search(ans):
        notes.append("现在是 %s" % _hm(now))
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
                # "快两点了"是约数，容差放到 60 分钟，别为这个挑她
                tol = 60 if "快" in (m.group(0) or "") else CLOCK_GAP_MIN
                if gap > tol:
                    notes.append("现在是 %s，不是「%s」" % (_hm(now), (m.group(0) or "").strip()))

    if not notes:
        return ""
    note = "（%s）" % "；".join(notes)
    # 2026-11-09：测试会直接调 check() 造"她说错了"的样例，以前每次都往真账本里写一行——
    # 11-07/11-08 账本里那几条"第 300/302 章看完了"全是验收造的。跟 obs 一样加个开关。
    if os.environ.get("XH_NO_OBS") == "1" or os.environ.get("XH_SANDBOX") == "1":
        return note
    try:
        with LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": now.isoformat(timespec="seconds"),
                                "said": ans[:120], "note": note,
                                "reading_chapter": ch}, ensure_ascii=False) + "\n")
    except Exception as e:
        # 2026-10-30 审计：未核实账写不进 = 对账少算，要吭声。
        try:
            import sys as _sys
            print("[stale] 未核实账没写进去（%s）" % str(e)[:80], file=_sys.stderr, flush=True)
        except Exception:
            pass
    return note


if __name__ == "__main__":
    import sys
    text = " ".join(sys.argv[1:]) or "第 72 章看完了，现在是下午三点。"
    print("提醒：", check(text) or "（没有）")
