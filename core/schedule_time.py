#!/usr/bin/env python3
"""纯函数时间解析与格式化模块。

约束：
- 无数据库连接、无文件系统 I/O、无环境变量读取、无系统时钟调用（datetime.now）、无 HTTP；
- 所有解析函数均显式接收 `now: datetime`，确保同一 `now` 下完全确定、可重放；
- 兼容 Python 3.9+。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
from typing import Optional, Tuple, Union

CST = timezone(timedelta(hours=8))
WEEKDAY_CN = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7}
_WEEKDAY_NAMES = {1: "周一", 2: "周二", 3: "周三", 4: "周四", 5: "周五", 6: "周六", 7: "周日"}


def _cn_number(s: str) -> int:
    """纯中文数字 -> 整数（零..九十九 / 两 / 21）；非法返回 -1。"""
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
    """结构化提醒时间与周期结果。"""
    due_at: datetime
    rule: str


@dataclass(frozen=True)
class ParseError:
    """结构化时间解析错误（附机器可读错误码与用户提示文案）。"""
    code: str
    message: str


def _ensure_aware(now: datetime) -> datetime:
    if now is None:
        raise ValueError("now 参数必填（纯函数模块不读取系统时钟）")
    return now if now.tzinfo is not None else now.replace(tzinfo=CST)


def parse_self_when(when: str, now: datetime) -> Optional[datetime]:
    """把『16:30 / 明天 09:00 / 下午三点』解析成具体时刻；认不出返回 None。"""
    cur = _ensure_aware(now)
    w = (when or "").strip()
    if not w:
        return None
    base = cur
    if "明天" in w or "明早" in w or "明晚" in w:
        base = base + timedelta(days=1)
    m = re.search(r"([0-9]{1,2}|[零一二三四五六七八九十两]{1,3})\s*[:：点]\s*([0-9]{1,2})?", w)
    if not m:
        return None
    hh = int(m.group(1)) if m.group(1).isdigit() else _cn_number(m.group(1))
    mm = int(m.group(2) or 0)
    if hh < 0:
        return None
    if "下午" in w or "晚上" in w or "傍晚" in w:
        if hh < 12:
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
    """按周期规则对齐首次触发时间，避免 due_at 与 repeat_rule 的星期或时刻错位。"""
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
    """内部带错误码的提醒时间解析，返回 (target_dt, err_code, err_msg, inferred_repeat)。"""
    cur = _ensure_aware(now)
    tz = cur.tzinfo
    w = (when or "").strip()
    if not w:
        return None, "empty_when", "没给提醒时间。写成 21:00、今晚9点半、明天 08:30 或 30分钟后 这样。", ""

    # 1) 相对时长：先匹配『N个半小时后』，再匹配『半小时后』，防子串抢先命中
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
        return None, "non_positive_relative", "相对时间须大于 0（%s）。" % w[:30], ""
    m_min = re.search(r"([0-9]{1,4}|[零一二三四五六七八九十两]{1,3})\s*分钟?以?后", w)
    if m_min:
        m_raw = m_min.group(1)
        dm = int(m_raw) if m_raw.isdigit() else _cn_number(m_raw)
        if dm > 0:
            return (cur + timedelta(minutes=dm)).replace(second=0, microsecond=0), "", "", ""
        return None, "non_positive_relative", "相对时间须大于 0（%s）。" % w[:30], ""
    if "小时" in w or "分钟" in w:
        return None, "invalid_relative", "相对时间没看懂或已过去（%s）。写成 30分钟后 / 2小时后 这样。" % w[:30], ""

    # 2) 提取时分（支持 HH:MM、H点半、H点一刻、H点三刻、H点M分、H点）
    m_tm = re.search(
        r"(?:^|[^0-9])([0-9]{1,2}|[零一二三四五六七八九十两]{1,3})\s*[:：点时]\s*"
        r"(半|一刻|三刻|[0-9]{1,2}|[零一二三四五六七八九十两]{1,3})?",
        w,
    )
    if not m_tm:
        return None, "invalid_time", "时间没看懂（%s）。写成 21:00、今晚9点半、明天 08:30 或 30分钟后 这样。" % w[:30], ""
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
        return None, "invalid_time_number", "时间数字没看懂（%s）。" % w[:30], ""

    midnight_roll = 0
    if any(k in w for k in ("晚上", "今晚", "明晚", "午夜")) and hh == 12:
        hh = 0
        midnight_roll = 1
    elif any(k in w for k in ("下午", "晚上", "傍晚", "今晚", "明晚")) and 1 <= hh < 12:
        hh += 12
    elif "中午" in w and 1 <= hh <= 3:
        hh += 12
    elif "凌晨" in w:
        if hh == 12:
            hh = 0
        elif hh > 12:
            return None, "time_out_of_range", "小时或分钟超出范围（%s）。" % w[:30], ""
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None, "time_out_of_range", "小时或分钟超出范围（%s）。" % w[:30], ""

    inferred_repeat = ""
    if "每天" in w or "每日" in w:
        inferred_repeat = "daily:%02d:%02d" % (hh, mm)

    # 3) 星期表达（每周五 / 下周五 / 周五 / 星期日 / 礼拜天）
    m_wk = re.search(r"(每|下)?(?:周|星期|礼拜)([一二三四五六日天1-7])", w)
    if m_wk:
        prefix, dow_raw = m_wk.group(1), m_wk.group(2)
        dow = int(dow_raw) if dow_raw.isdigit() else WEEKDAY_CN.get(dow_raw, 0)
        if not (1 <= dow <= 7):
            return None, "invalid_weekday", "星期没看懂（%s）。" % w[:30], ""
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

    # 4) 显式年月日 / 无年份月日
    m_ymd = re.search(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})", w)
    m_md = None if m_ymd else re.search(r"(?<!\d)(\d{1,2})(?:月|[-/])(\d{1,2})(?:[日号]|(?=\s|$))", w)
    explicit_date = False
    if m_ymd:
        explicit_date = True
        try:
            target = datetime(int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3)), hh, mm, 0, tzinfo=tz)
        except ValueError:
            return None, "invalid_date", "日期不合法（%s）。" % w[:30], ""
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
                return None, "invalid_date", "日期不合法（%s）。" % w[:30], ""
    else:
        # 5) 相对日期关键词或纯时刻
        day_off = midnight_roll
        explicit_today = any(k in w for k in ("今天", "今晚", "今早"))
        if "后天" in w:
            day_off += 2
            explicit_date = True
        elif any(k in w for k in ("明天", "明早", "明晚")):
            day_off += 1
            explicit_date = True
        elif explicit_today:
            explicit_date = True
        target = (cur + timedelta(days=day_off)).replace(hour=hh, minute=mm, second=0, microsecond=0)
        if target <= cur:
            if explicit_today and not inferred_repeat:
                return None, "past_today", "今天 %02d:%02d 已经过了；要定明天请写「明天 %02d:%02d」。" % (hh, mm, hh, mm), ""
            if not explicit_date or inferred_repeat:
                target = target + timedelta(days=1)

    if explicit_date and target <= cur and not inferred_repeat:
        return None, "past_date", "这个时间（%s）已经过了，没法排过去的时间。" % target.strftime("%Y-%m-%d %H:%M"), ""
    return target, "", "", inferred_repeat


def parse_remind_when(when: str, now: datetime) -> Tuple[Optional[datetime], str, str]:
    """解析提醒时间，返回 (target_dt, err_msg, inferred_repeat)。"""
    target, _code, err_msg, inferred = _parse_remind_when_coded(when, now)
    return target, err_msg, inferred


def parse_remind_repeat(repeat: str, target_dt: datetime, inferred: str = "") -> Tuple[str, str]:
    """将重复参数规范为 '' / daily:HH:MM / weekly:D:HH:MM。"""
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
        return "", "daily 重复时间不合法：%s" % repeat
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
    return "", "重复规则没看懂（%s）。支持：留空(一次) / daily(每天) / weekly / 每周一..每周日。" % repeat[:30]


def fmt_repeat_cn(rule: str) -> str:
    """将内部周期规则格式化为中文可读标签。"""
    if not rule:
        return "一次"
    if rule.startswith("daily:"):
        return "每天 %s" % rule[6:]
    if rule.startswith("weekly:"):
        parts = rule.split(":")
        try:
            return "每%s %s:%s" % (_WEEKDAY_NAMES.get(int(parts[1]), parts[1]), parts[2], parts[3] if len(parts) > 3 else "00")
        except Exception:
            return rule
    return rule


def parse_reminder(when: str, repeat: str, now: datetime) -> Union[ScheduleSpec, ParseError]:
    """统一结构化入口：parse_reminder(when, repeat, now) -> ScheduleSpec | ParseError。"""
    cur = _ensure_aware(now)
    target, err_code, err_msg, inferred = _parse_remind_when_coded(when, cur)
    if target is None:
        return ParseError(code=err_code or "invalid_when", message=err_msg)
    rule, rep_err = parse_remind_repeat(repeat, target, inferred)
    if rep_err:
        return ParseError(code="invalid_repeat", message=rep_err)
    due = align_due_to_rule(target, rule, cur)
    return ScheduleSpec(due_at=due, rule=rule)
