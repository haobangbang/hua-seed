#!/usr/bin/env python3
"""Pure-function natural-language schedule/time parser and formatter.

Constraints:
- Zero DB access, zero file I/O, zero env reads, zero wall-clock calls (`datetime.now()`), zero HTTP;
- Every parser accepts an explicit `now: datetime` for deterministic replay and testing;
- Supports both Chinese and English time expressions, compatible with Python 3.9+.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
from typing import Optional, Tuple, Union

CST = timezone(timedelta(hours=8))
WEEKDAY_CN = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7}
_WEEKDAY_NAMES = {1: "Mon", 2: "Tue", 3: "Wed", 4: "Thu", 5: "Fri", 6: "Sat", 7: "Sun"}


def _cn_number(s: str) -> int:
    """Convert Chinese numerals or ASCII digits to int; return -1 if invalid."""
    s = (s or "").strip()
    if not s:
        return -1
    if s.isdigit():
        return int(s)
    unit = {"十": 10, "百": 100, "千": 1000}
    num = {
        "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
        "六": 6, "七": 7, "八": 8, "九": 9,
    }
    total, cur = 0, 0
    for ch in s:
        if ch in num:
            cur = num[ch]
        elif ch in unit:
            total += (cur or 1) * unit[ch]
            cur = 0
        else:
            return -1
    return total + cur


@dataclass(frozen=True)
class ScheduleSpec:
    """Parsed reminder timestamp and repeat rule."""
    due_at: datetime
    rule: str


@dataclass(frozen=True)
class ParseError:
    """Structured time-parsing error with machine-readable code and message."""
    code: str
    message: str


def _ensure_aware(now: datetime) -> datetime:
    if now is None:
        raise ValueError("`now` is required (pure module never reads wall-clock time)")
    return now if now.tzinfo is not None else now.replace(tzinfo=CST)


def parse_self_when(when: str, now: datetime) -> Optional[datetime]:
    """Parse expressions like '16:30', 'tomorrow 09:00', or '明天 09:00' into a datetime."""
    cur = _ensure_aware(now)
    w = (when or "").strip()
    if not w:
        return None
    base = cur
    if any(k in w.lower() for k in ("明天", "明早", "明晚", "tomorrow")):
        base = base + timedelta(days=1)
    m = re.search(r"([0-9]{1,2}|[零一二三四五六七八九十两]{1,3})\s*[:：点]\s*([0-9]{1,2})?", w)
    if not m:
        return None
    hh = int(m.group(1)) if m.group(1).isdigit() else _cn_number(m.group(1))
    mm = int(m.group(2) or 0)
    if hh < 0:
        return None
    if any(k in w.lower() for k in ("下午", "晚上", "傍晚", "pm")) and hh < 12:
        hh += 12
    if "凌晨" in w and hh >= 12:
        hh -= 12
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None
    t = base.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if t <= cur:
        t = t + timedelta(days=1)
    return t


def align_due_to_rule(target_dt: datetime, rule: str, now: datetime) -> datetime:
    """Align first `due_at` with its repeat rule so weekday and clock time stay consistent."""
    cur_dt = _ensure_aware(now)
    if target_dt.tzinfo is None:
        target_dt = target_dt.replace(tzinfo=cur_dt.tzinfo)
    if not rule:
        return target_dt
    if rule.startswith("daily:"):
        parts = rule.split(":")
        hh, mm = int(parts[1]), int(parts[2]) if len(parts) > 2 else 0
        cand = target_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand <= cur_dt:
            cand = cur_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if cand <= cur_dt:
                cand = cand + timedelta(days=1)
        return cand
    if rule.startswith("weekly:"):
        parts = rule.split(":")
        dow = int(parts[1])
        hh = int(parts[2])
        mm = int(parts[3]) if len(parts) > 3 else 0
        cand = target_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand.isoweekday() != dow or cand <= cur_dt:
            base = cur_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
            days = (dow - base.isoweekday()) % 7
            if days == 0 and base <= cur_dt:
                days = 7
            cand = base + timedelta(days=days)
        return cand
    return target_dt


def _parse_remind_when_coded(when: str, now: datetime) -> Tuple[Optional[datetime], str, str, str]:
    """Internal coded parser returning `(target_dt, err_code, err_msg, inferred_repeat)`."""
    cur = _ensure_aware(now)
    tz = cur.tzinfo
    w = (when or "").strip()
    if not w:
        return None, "empty_when", "Missing reminder time (e.g. '21:00', 'tomorrow 08:30', '+30m', '今晚9点半').", ""

    # 1) Relative offsets: match 'N个半小时后' before '半小时后' to prevent substring preemption
    m_plus = re.fullmatch(r"\+(\d{1,4})([mh])", w.lower())
    if m_plus:
        val, unit = int(m_plus.group(1)), m_plus.group(2)
        if val <= 0:
            return None, "non_positive_relative", "Relative offset must be positive (%s)." % w[:30], ""
        delta = timedelta(minutes=val) if unit == "m" else timedelta(hours=val)
        return (cur + delta).replace(second=0, microsecond=0), "", "", ""

    m_half_h = re.search(r"([0-9]{1,2}|[零一二三四五六七八九十两]{1,3})\s*个半小时以?后", w)
    if m_half_h:
        h_raw = m_half_h.group(1)
        dh = int(h_raw) if h_raw.isdigit() else _cn_number(h_raw)
        if dh >= 0:
            return (cur + timedelta(hours=dh, minutes=30)).replace(second=0, microsecond=0), "", "", ""
    if re.search(r"半个?小时以?后", w):
        return (cur + timedelta(minutes=30)).replace(second=0, microsecond=0), "", "", ""
    m_rel = re.search(
        r"([0-9]{1,3}|[零一二三四五六七八九十两]{1,3})\s*个?小时"
        r"(?:\s*(?:零|又)?\s*(半|[0-9]{1,2}|[零一二三四五六七八九十两]{1,3})\s*分钟?)?\s*以?后",
        w,
    )
    if m_rel:
        h_raw, m_raw = m_rel.group(1), m_rel.group(2)
        dh = int(h_raw) if h_raw.isdigit() else _cn_number(h_raw)
        if m_raw == "半":
            dm = 30
        elif m_raw:
            dm = int(m_raw) if m_raw.isdigit() else _cn_number(m_raw)
        else:
            dm = 0
        if dh >= 0 and dm >= 0 and (dh > 0 or dm > 0):
            return (cur + timedelta(hours=dh, minutes=dm)).replace(second=0, microsecond=0), "", "", ""
        return None, "non_positive_relative", "Relative duration must be positive (%s)." % w[:30], ""
    m_min = re.search(r"([0-9]{1,4}|[零一二三四五六七八九十两]{1,3})\s*分钟?以?后", w)
    if m_min:
        m_raw = m_min.group(1)
        dm = int(m_raw) if m_raw.isdigit() else _cn_number(m_raw)
        if dm > 0:
            return (cur + timedelta(minutes=dm)).replace(second=0, microsecond=0), "", "", ""
        return None, "non_positive_relative", "Relative duration must be positive (%s)." % w[:30], ""
    if "小时" in w or "分钟" in w:
        return None, "invalid_relative", "Could not parse relative duration (%s)." % w[:30], ""

    # 2) Extract hour and minute
    m_tm = re.search(
        r"(?:^|[^0-9])([0-9]{1,2}|[零一二三四五六七八九十两]{1,3})\s*[:：点时]\s*"
        r"(半|一刻|三刻|[0-9]{1,2}|[零一二三四五六七八九十两]{1,3})?",
        w,
    )
    if not m_tm:
        return None, "invalid_time", "Could not parse time (%s)." % w[:30], ""
    h_tok, m_tok = m_tm.group(1), m_tm.group(2)
    hh = int(h_tok) if h_tok.isdigit() else _cn_number(h_tok)
    if not m_tok:
        mm = 0
    elif m_tok == "半":
        mm = 30
    elif m_tok == "一刻":
        mm = 15
    elif m_tok == "三刻":
        mm = 45
    elif m_tok.isdigit():
        mm = int(m_tok)
    else:
        mm = _cn_number(m_tok)
    if hh < 0 or mm < 0:
        return None, "invalid_time_number", "Invalid time numerals (%s)." % w[:30], ""

    midnight_roll = 0
    if any(k in w for k in ("晚上", "今晚", "明晚", "午夜")) and hh == 12:
        hh = 0
        midnight_roll = 1
    elif any(k in w.lower() for k in ("下午", "晚上", "傍晚", "今晚", "明晚", "pm")) and 1 <= hh < 12:
        hh += 12
    elif "中午" in w and 1 <= hh <= 3:
        hh += 12
    elif "凌晨" in w:
        if hh == 12:
            hh = 0
        elif hh > 12:
            return None, "time_out_of_range", "Hour/minute out of range (%s)." % w[:30], ""
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None, "time_out_of_range", "Hour/minute out of range (%s)." % w[:30], ""

    inferred_repeat = ""
    if any(k in w.lower() for k in ("每天", "每日", "daily", "every day")):
        inferred_repeat = "daily:%02d:%02d" % (hh, mm)

    # 3) Weekday expressions
    m_wk = re.search(r"(每|下)?(?:周|星期|礼拜)([一二三四五六日天1-7])", w)
    if m_wk:
        prefix, dow_raw = m_wk.group(1), m_wk.group(2)
        dow = int(dow_raw) if dow_raw.isdigit() else WEEKDAY_CN.get(dow_raw, 0)
        if not (1 <= dow <= 7):
            return None, "invalid_weekday", "Invalid weekday (%s)." % w[:30], ""
        if prefix == "每":
            inferred_repeat = "weekly:%d:%02d:%02d" % (dow, hh, mm)
        base = cur.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if prefix == "下":
            days = 7 - cur.isoweekday() + dow
        else:
            days = (dow - base.isoweekday()) % 7
            if days == 0 and base <= cur:
                days = 7
        return base + timedelta(days=days + midnight_roll), "", "", inferred_repeat

    # 4) Explicit YYYY-MM-DD or MM-DD (year-rollover safe)
    m_ymd = re.search(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})", w)
    m_md = None if m_ymd else re.search(r"(?<!\d)(\d{1,2})(?:月|[-/])(\d{1,2})(?:[日号]|(?=\s|$))", w)
    explicit_date = False
    if m_ymd:
        explicit_date = True
        try:
            target = datetime(int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3)), hh, mm, 0, tzinfo=tz)
        except ValueError:
            return None, "invalid_date", "Invalid date (%s)." % w[:30], ""
        target = target + timedelta(days=midnight_roll)
    elif m_md:
        explicit_date = True
        mon, day = int(m_md.group(1)), int(m_md.group(2))
        try:
            target = datetime(cur.year, mon, day, hh, mm, 0, tzinfo=tz) + timedelta(days=midnight_roll)
        except ValueError:
            target = None
        if target is None or target <= cur:
            try:
                target = datetime(cur.year + 1, mon, day, hh, mm, 0, tzinfo=tz) + timedelta(days=midnight_roll)
            except ValueError:
                return None, "invalid_date", "Invalid date (%s)." % w[:30], ""
    else:
        # 5) Relative day keywords or bare clock time
        day_off = midnight_roll
        explicit_today = any(k in w.lower() for k in ("今天", "今晚", "今早", "today", "tonight"))
        if "后天" in w:
            day_off += 2
            explicit_date = True
        elif any(k in w.lower() for k in ("明天", "明早", "明晚", "tomorrow")):
            day_off += 1
            explicit_date = True
        elif explicit_today:
            explicit_date = True
        target = (cur + timedelta(days=day_off)).replace(hour=hh, minute=mm, second=0, microsecond=0)
        if target <= cur:
            if explicit_today and not inferred_repeat:
                return None, "past_today", "Time %02d:%02d today has already passed." % (hh, mm), ""
            if not explicit_date or inferred_repeat:
                target = target + timedelta(days=1)

    if explicit_date and target <= cur and not inferred_repeat:
        return None, "past_date", "Cannot schedule a past timestamp (%s)." % target.strftime("%Y-%m-%d %H:%M"), ""
    return target, "", "", inferred_repeat


def parse_remind_when(when: str, now: datetime) -> Tuple[Optional[datetime], str, str]:
    """Parse reminder time, returning `(target_dt, err_msg, inferred_repeat)`."""
    target, _code, err_msg, inferred = _parse_remind_when_coded(when, now)
    return target, err_msg, inferred


def parse_remind_repeat(repeat: str, target_dt: datetime, inferred: str = "") -> Tuple[str, str]:
    """Normalize repeat rule into `''`, `'daily:HH:MM'`, or `'weekly:D:HH:MM'`."""
    r = (repeat or "").strip().lower()
    if not r:
        return inferred, ""
    if r in ("once", "none", "no", "false", "0", "一次", "一次性", "不重复"):
        return "", ""
    hh, mm = target_dt.hour, target_dt.minute
    if r in ("daily", "day", "每天", "每日"):
        return "daily:%02d:%02d" % (hh, mm), ""
    m_d = re.fullmatch(r"daily:(\d{1,2})(?::(\d{1,2}))?", r)
    if m_d:
        dh, dm = int(m_d.group(1)), int(m_d.group(2) or 0)
        if 0 <= dh <= 23 and 0 <= dm <= 59:
            return "daily:%02d:%02d" % (dh, dm), ""
        return "", "Invalid daily repeat time: %s" % repeat
    if r in ("weekly", "week", "每周", "每星期"):
        return "weekly:%d:%02d:%02d" % (target_dt.isoweekday(), hh, mm), ""
    m_w_cn = re.search(r"(?:每)?(?:周|星期|礼拜)([一二三四五六日天1-7])", r)
    if m_w_cn:
        raw_d = m_w_cn.group(1)
        dow = int(raw_d) if raw_d.isdigit() else WEEKDAY_CN.get(raw_d, 0)
        if 1 <= dow <= 7:
            return "weekly:%d:%02d:%02d" % (dow, hh, mm), ""
    m_w = re.fullmatch(r"weekly:([1-7])(?::(\d{1,2})(?::(\d{1,2}))?)?", r)
    if m_w:
        dow = int(m_w.group(1))
        wh = int(m_w.group(2)) if m_w.group(2) is not None else hh
        wm = int(m_w.group(3)) if m_w.group(3) is not None else mm
        if 0 <= wh <= 23 and 0 <= wm <= 59:
            return "weekly:%d:%02d:%02d" % (dow, wh, wm), ""
    return "", "Unrecognized repeat rule (%s). Supported: once / daily / weekly." % repeat[:30]


def fmt_repeat(rule: str) -> str:
    """Format an internal repeat rule for display."""
    if not rule:
        return "once"
    if rule.startswith("daily:"):
        return "daily %s" % rule[6:]
    if rule.startswith("weekly:"):
        parts = rule.split(":")
        try:
            return "every %s %s:%s" % (
                _WEEKDAY_NAMES.get(int(parts[1]), parts[1]),
                parts[2],
                parts[3] if len(parts) > 3 else "00",
            )
        except Exception:
            return rule
    return rule


fmt_repeat_cn = fmt_repeat


def parse_reminder(when: str, repeat: str, now: datetime) -> Union[ScheduleSpec, ParseError]:
    """Unified structured entry point returning `ScheduleSpec | ParseError`."""
    cur = _ensure_aware(now)
    target, err_code, err_msg, inferred = _parse_remind_when_coded(when, cur)
    if target is None:
        return ParseError(code=err_code or "invalid_when", message=err_msg)
    rule, rep_err = parse_remind_repeat(repeat, target, inferred)
    if rep_err:
        return ParseError(code="invalid_repeat", message=rep_err)
    due = align_due_to_rule(target, rule, cur)
    return ScheduleSpec(due_at=due, rule=rule)
