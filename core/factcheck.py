#!/usr/bin/env python3
"""hua-seed · Outbound fact-checking and evidence gates (consumes ToolResult receipts)."""
import os
import re
from datetime import datetime

CN_NUM = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}

NEWS_MARKS = [
    "热搜", "微博", "央视", "足协", "声明", "通报", "官宣", "被处置", "封杀",
    "停播", "比分", "绝杀", "进球", "交涉", "道歉", "辟谣",
]


def _cn2int(s: str) -> int:
    s = (s or "").strip()
    if s.isdigit():
        return int(s)
    if s in CN_NUM:
        return CN_NUM[s]
    if len(s) == 2 and s[0] == "十":
        return 10 + CN_NUM.get(s[1], 0)
    if len(s) == 2 and s[1] == "十":
        return CN_NUM.get(s[0], 0) * 10
    if len(s) == 3 and s[1] == "十":
        return CN_NUM.get(s[0], 0) * 10 + CN_NUM.get(s[2], 0)
    return -1


def _news_claims(ans: str) -> list:
    """Detect detailed breaking-news assertions made without a web lookup."""
    a = ans or ""
    hits = [m for m in NEWS_MARKS if m in a]
    if len(hits) >= 2 and len(a) <= 400:
        return hits
    return []


def _cn_number(s: str) -> int:
    """Parse Chinese numerals or ASCII digits into an integer."""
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


def _bad_chapter_claims(ans: str, real: int) -> list:
    """Compare claimed reading chapter against actual verified chapter (>3 chapters off)."""
    if real <= 0:
        return []
    out = []
    for m in re.finditer(r"(看到|读到|现在到|停在|已经到了?)\s*第?\s*([零一二三四五六七八九十百千0-9]+)\s*章", ans):
        n = _cn_number(m.group(2))
        past = any(k in ans for k in ("那段", "的时候", "那会儿", "当时", "前面"))
        if n > 0 and n > real + 3:
            out.append((m.group(0), n))
        elif n > 0 and not past and ("了" in m.group(0) or "了" in ans[m.end():m.end() + 3]) and abs(n - real) > 3:
            out.append((m.group(0), n))
    for m in re.finditer(r"\b(?:read to|reached|at|on)\s+chapter\s+(\d+)\b", ans, re.I):
        n = int(m.group(1))
        if abs(n - real) > 3:
            out.append((m.group(0), n))
    return out


def _bad_time_claims(ans: str, now_hour: int) -> list:
    """Detect clock-hour claims that contradict the live local hour by >2 hours."""
    bad = []
    for m in re.finditer(r"(?:现在|已经|都|快到|快|马上|眼看)\s*([零一二三四五六七八九十两0-9]{1,2})\s*点", ans):
        h = _cn2int(m.group(1))
        if h < 0:
            continue
        cands = [h, h + 12]
        if min(abs(c - now_hour) for c in cands) > 2:
            bad.append(m.group(0))
    return bad


_USER_PAST_RE = re.compile(
    r"(?:你(?:之前)?(?:那天|昨天|前两天|前几天)|\byou\s+(?:said|mentioned)\s+(?:yesterday|the other day)\b)",
    re.I,
)
_PAST_DAY_SLIP_RE = re.compile(
    r"(?:我那天|那天|昨天|前两天|前几天|之前那天|\b(?:the other day|yesterday|a few days ago)\b)",
    re.I,
)
_WEB_ANAPHORA_RE = re.compile(
    r"(?:翻它|看它|点开它|读它|扫到它|翻的时候|看的时候|点开的时候|读的时候|扫到的时候"
    r"|那页|这页|这个项目|这个仓库|这份\s*README|这篇\s*README|README|\b(?:that page|this repo|that repo|browsing it)\b)",
    re.I,
)
_WEB_FAIL_CTX_RE = re.compile(
    r"(?:打不开|没打开|连不上|进不去|没看成|没刷出来|加载不出来|没出来|\b(?:couldn't open|failed to load|unreachable)\b)",
    re.I,
)


def _bad_today_web_time_claims(ans: str, today_web_keywords, used_web_this_turn: bool = False) -> list:
    """Detect past-day slips (e.g. 'the other day' / 'yesterday') about a web page visited today."""
    if not ans or (not today_web_keywords and not used_web_this_turn):
        return []
    kws = [str(k).strip().lower() for k in (today_web_keywords or []) if str(k).strip()]
    if not (used_web_this_turn or any(k in ans.lower() for k in kws)):
        return []
    hits = []
    for clause in re.split(r"[，,。！？!?；;\n]+", ans):
        cleaned = _USER_PAST_RE.sub("", clause)
        m = _PAST_DAY_SLIP_RE.search(cleaned)
        if not m:
            continue
        if _WEB_FAIL_CTX_RE.search(cleaned):
            continue
        clow = cleaned.lower()
        linked = any(k in clow for k in kws) or bool(_WEB_ANAPHORA_RE.search(cleaned))
        if linked and m.group(0) not in hits:
            hits.append(m.group(0))
    return hits


_EXEC_TOOLS = (
    "run_cmd", "run_python", "confirm_action", "watch_video",
    "apply_edit", "read_book", "mission", "self_schedule",
)
_WRITE_TOOLS = ("apply_edit", "write_file")
_UNEXEC_MARKS = (
    "[Restricted]", "【未执行】", "没有待批准", "已经挂了待批", "（要你点头）", "（运行模式限制）",
    "编号对不上", "没这个待批", "还没说", "没说同意", "沙箱没就位", "不敢跑", "被拦下了",
    "本次未写入", "这次没写", "缺参数", "编号格式不对",
)
_START_CLAIM_RE = re.compile(
    r"(?:(?:我现在|我这就|已经|已|正在|先帮你|开始帮你|开始给你|马上)(?:开始)?"
    r"(?:提取|转换|转成|转格式|开跑|开转|执行|跑起来|处理|生成|导出|下载|整理|扫描|分析|抽帧|抽取|写入|修改|备份|清理)"
    r"|(?:开始提取|开始转换|开始转格式|开始执行|已经开跑|正在跑|正在提取|正在转换|已经在跑|已经开始跑))"
)
_START_COND_RE = re.compile(
    r"(还没开始|没有开始|没开始|没开工|没跑起来|没执行|还没执行|没启动|还没启动"
    r"|等你点头|你回一句|你说可以|你同意后|同意后我就|点完头|挂了待批|挂进待批|等待批准|待批流程)"
)
_WRITE_STRONG_RE = re.compile(
    r"(?:记进文件|写到文件|存入文件|保存到文件|写入文件|更新进文件|落盘了|已经落盘|改好了文件"
    r"|写进.{0,24}(?:文件|文档|规则|档案|\.(?:md|txt|py|json|yaml))"
    r"|我(?:已|已经|刚|刚刚)?新建了.{0,20}(?:文件|文档|规则|档案|\.(?:md|txt|py|json|yaml))"
    r"|\b(?:saved to disk|written to file|file updated)\b)",
    re.I,
)
_WRITE_CTX_RE = re.compile(r"(?:文件|文档|落盘|\.(?:md|txt|py|json|yaml))")
_WRITE_LOOSE_RE = re.compile(
    r"(?:改好了|已经改好|已经改完|已经写好了|写进去了?|已保存|保存好了|已经保存|已经写入|已写入"
    r"|那就写进|这就写进|已经写进|我新建了)"
)
_WRITE_COND_RE = re.compile(
    r"(还没写|没有写|没写进|没写成|没落盘|还没落盘|未写入|没有写入|不存在|还没存在"
    r"|等你点头|你点头我就|你点头后|先给你看|给你过一眼|只是提案|生成了提案|先提了.{0,4}提案"
    r"|待批|只是草稿|还是草稿|草稿阶段|先不写|我不写|\b(?:not saved yet|pending approval|draft only)\b)",
    re.I,
)


def _claims_file_write(text: str, trace) -> bool:
    """Two-tier check for file-write claims (avoids false positives on casual chat)."""
    if _WRITE_COND_RE.search(text):
        return False
    if _WRITE_STRONG_RE.search(text):
        return True
    in_file_ctx = bool(_WRITE_CTX_RE.search(text)) or _has_propose_only(trace) or _has_failed_write(trace)
    return in_file_ctx and bool(_WRITE_LOOSE_RE.search(text))


_REMIND_CLAIM_RE = re.compile(
    r"(?:(?:已经|已|刚|刚刚)?(?:定好了?|排好了?|排上了?|设好了?|约好了?)(?:.{0,14}(?:提醒|闹钟|喊你|叫你))"
    r"|(?:(?:提醒|闹钟).{0,10}(?:已经|已|帮你|给你)?(?:定好|排好|排上|设好|约好))"
    r"|(?:到点(?:前)?(?:我会|会|就|再)?(?:喊你|叫你|提醒你|发消息(?:喊|叫|提醒)你|通知你))"
    r"|(?:(?:今晚|明早|明天|后天|每天|每周[一二三四五六日天]?|半个?小时以?后|\d{1,3}\s*分钟?以?后|\d{1,2}\s*[:：点]\s*\d{0,2})"
    r".{0,10}(?:(?:准点|按时|我会|会|就)?(?:喊你一声|叫你一声|准点叫你|准点喊你|提醒你|发消息(?:喊|叫|提醒)你)))"
    r"|\b(?:reminder is set|i'?ve set a reminder|scheduled a reminder)\b)",
    re.I,
)
_REMIND_TASK_ONLY_RE = re.compile(r"(?:定好了?|排好了?|排上了?|约好了?).{0,8}任务\s*#?\d+")
_REMIND_Q_RE = re.compile(r"提醒|喊我|叫我|闹钟|\bremind\b", re.I)
_REMIND_COND_RE = re.compile(
    r"(还没定|没有定|没定好|没定上|没定成|没排上|排不了|定不了|没创建|还没创建|看不到提醒|没有提醒工具"
    r"|要不要我|需要我|让我定|如果你要|你让我|已经取消|取消了|之前定过|早就定过|昨天定过|昨晚定过|上次定过"
    r"|\b(?:not set yet|cancelled|failed to set)\b)",
    re.I,
)
_REMIND_OK_MARKS = ("已定好提醒", "已修改提醒", "已添加提醒", "这条提醒已经定过了", "Added reminder #")


def _tool_succeeded(t: dict) -> bool:
    """Prefer structured `status == 'ok'` from ToolResult; fall back to legacy text checks."""
    st = t.get("status")
    if st is not None:
        return st == "ok"
    res = str(t.get("result") or "")
    if any(m in res for m in _UNEXEC_MARKS):
        return False
    return not res.startswith(("工具出错了", "跑失败了", "越界了", "（运行模式限制）", "[Restricted]"))


def _has_real_remind(trace) -> bool:
    """Compute final net active reminder state across the turn (scheduled minus cancelled)."""
    active = set()
    for t in (trace or []):
        if not isinstance(t, dict) or str(t.get("name") or "") != "remind":
            continue
        eff = t.get("effect")
        if eff is not None:
            if not _tool_succeeded(t):
                continue
            tid = str(t.get("target_id")) if t.get("target_id") is not None else "?"
            if eff in ("scheduled", "updated", "duplicate"):
                active.add(tid)
            elif eff == "cancelled":
                if tid != "?":
                    active.discard(tid)
                else:
                    active.clear()
            continue
        args = t.get("args") if isinstance(t.get("args"), dict) else {}
        act = str(args.get("action") or "add").strip().lower()
        if act in ("list", "cancel"):
            if act == "cancel" and _tool_succeeded(t):
                res = str(t.get("result") or "")
                if "已取消提醒" in res or res.startswith(("已取消", "Cancelled")):
                    m = re.search(r"#(\d+)", res)
                    if m:
                        active.discard(m.group(1))
                    else:
                        active.clear()
            continue
        if not _tool_succeeded(t):
            continue
        res = str(t.get("result") or "")
        if any(m in res for m in _REMIND_OK_MARKS):
            m = re.search(r"#(\d+)", res)
            active.add(m.group(1) if m else "?")
    return bool(active)


def _has_self_schedule_only(trace) -> bool:
    return any(isinstance(t, dict) and str(t.get("name") or "") == "self_schedule" for t in (trace or []))


def _claims_remind_set(text: str, q: str = "") -> bool:
    if _REMIND_COND_RE.search(text):
        return False
    if _REMIND_CLAIM_RE.search(text):
        return True
    if _REMIND_Q_RE.search(str(q or "")) and _REMIND_TASK_ONLY_RE.search(text):
        return True
    return False


def _write_target(t: dict) -> str:
    facts = t.get("facts") if isinstance(t.get("facts"), dict) else {}
    if facts.get("path"):
        return str(facts["path"]).strip()
    res = str(t.get("result") or "")
    m = re.search(r"已写入\s+([^\s（(]+)", res)
    if m:
        return m.group(1).strip("`")
    args = t.get("args") if isinstance(t.get("args"), dict) else {}
    return str(args.get("path") or "").strip()


def _write_targets(trace):
    ok_targets, bad_targets = [], []
    for t in (trace or []):
        if not isinstance(t, dict) or str(t.get("name") or "") not in _WRITE_TOOLS:
            continue
        target = _write_target(t)
        eff = t.get("effect")
        if eff is not None:
            facts = t.get("facts") if isinstance(t.get("facts"), dict) else {}
            if _tool_succeeded(t) and eff == "written" and facts.get("verified", True):
                if target:
                    ok_targets.append(target)
            else:
                bad_targets.append(target)
            continue
        res = str(t.get("result") or "")
        if _tool_succeeded(t) and "读回核对：不一致" not in res:
            if target:
                ok_targets.append(target)
        else:
            bad_targets.append(target)
    return ok_targets, bad_targets


def _claimed_write_paths(text: str) -> list:
    pat = re.compile(r"(?<![\w/.-])((?:[\w.\-]+/)*[\w.\-\u4e00-\u9fff]+\.(?:md|txt|py|json|yaml|yml|log|sh|toml|csv|ini))")
    return list(dict.fromkeys(m.group(1).strip("`") for m in pat.finditer(text or "")))


def _same_target(a: str, b: str) -> bool:
    a, b = a.lstrip("./"), b.lstrip("./")
    return bool(a and b and (a == b or a.endswith("/" + b) or b.endswith("/" + a)))


def _write_claim_ok(text: str, trace) -> bool:
    """Match claimed file paths against verified write receipts."""
    ok_targets, bad_targets = _write_targets(trace)
    claimed = _claimed_write_paths(text)
    if claimed:
        for want in claimed:
            if any(_same_target(want, x) for x in bad_targets):
                return False
            if not any(_same_target(want, x) for x in ok_targets):
                return False
        return True
    if bad_targets:
        return False
    return bool(ok_targets)


def _has_real_write(trace) -> bool:
    ok_targets, bad_targets = _write_targets(trace)
    return bool(ok_targets) and not bad_targets


def _has_propose_only(trace) -> bool:
    for t in (trace or []):
        if not isinstance(t, dict) or str(t.get("name") or "") != "propose_edit":
            continue
        eff = t.get("effect")
        if eff is not None:
            if _tool_succeeded(t) and eff == "proposed":
                return True
            continue
        st = t.get("status")
        if st is None or st == "ok":
            return True
    return False


def _has_failed_write(trace) -> bool:
    for t in (trace or []):
        if not isinstance(t, dict) or str(t.get("name") or "") not in _WRITE_TOOLS:
            continue
        eff = t.get("effect")
        if eff is not None:
            facts = t.get("facts") if isinstance(t.get("facts"), dict) else {}
            if not _tool_succeeded(t) or eff != "written" or not facts.get("verified", True):
                return True
            continue
        st = t.get("status")
        if st is not None and st != "ok":
            return True
        res = str(t.get("result") or "")
        if any(m in res for m in _UNEXEC_MARKS) or res.startswith(("工具出错了", "跑失败了", "越界了")):
            return True
    return False


def _has_real_execution(trace) -> bool:
    for t in (trace or []):
        if not isinstance(t, dict) or str(t.get("name") or "") not in _EXEC_TOOLS:
            continue
        eff = t.get("effect")
        if eff is not None:
            if _tool_succeeded(t) and eff not in ("none", "queued_pending", "noop", "timeout"):
                return True
            continue
        st = t.get("status")
        if st is not None:
            if st == "ok":
                return True
            continue
        res = str(t.get("result") or "")
        if any(m in res for m in _UNEXEC_MARKS):
            continue
        if res.startswith(("工具出错了", "跑失败了")):
            continue
        return True
    return False


def _has_pending_queued(trace) -> bool:
    for t in (trace or []):
        if not isinstance(t, dict):
            continue
        if t.get("effect") == "queued_pending":
            return True
        if "已经挂了待批" in str(t.get("result") or ""):
            return True
    return False


_SEND_TOOLS = ("send_sticker", "notify_send", "wechat_send")
_SEND_FAIL_CLAIM_RE = re.compile(
    r"(?:(?:现在|目前|这会儿|暂时|刚才)?(?:发不出去|发不了|没发出去|没能发出去|发不出)"
    r"|\b(?:can't send|couldn't send|failed to send|unable to send)\b)",
    re.I,
)
_SEND_FAIL_COND_RE = re.compile(
    r"(?:不是发不出去|不是发不了|已经发出去了|刚发出去了|发出去了|以前发不出去|之前发不出去|之前发不了|要是发不出去|如果发不出去"
    r"|\b(?:already sent|was sent|if it fails to send)\b)",
    re.I,
)


def _sent_tools_conflict(text: str, trace) -> list:
    """Detect contradiction where an outbound send tool confirmed `sent` but reply claims it failed."""
    if not text or not _SEND_FAIL_CLAIM_RE.search(text) or _SEND_FAIL_COND_RE.search(text):
        return []
    last_state = {}
    for t in (trace or []):
        if not isinstance(t, dict):
            continue
        name = str(t.get("name") or "")
        if name not in _SEND_TOOLS:
            continue
        eff = t.get("effect")
        if eff is not None:
            last_state[name] = eff if _tool_succeeded(t) else "failed"
        else:
            res = str(t.get("result") or "")
            if res.startswith("表情包发出去了：") or "已发送" in res or "sent" in res.lower():
                last_state[name] = "sent"
            elif "排着队" in res or "queued" in res.lower():
                last_state[name] = "queued"
            elif not _tool_succeeded(t) or res.startswith(("发图失败", "没发出去", "发送失败")):
                last_state[name] = "failed"
    if any(st in ("failed", "queued") for st in last_state.values()):
        return []
    return [name for name, st in last_state.items() if st == "sent"]


def _read_book_progress(trace) -> int:
    """Extract verified chapter progress from `read_book` ToolResult receipts."""
    real = 0
    for t in (trace or []):
        if not isinstance(t, dict) or str(t.get("name") or "") != "read_book":
            continue
        if not _tool_succeeded(t):
            continue
        facts = t.get("facts") if isinstance(t.get("facts"), dict) else {}
        ch = facts.get("to_chapter") or facts.get("chapter") or 0
        try:
            ch_i = int(ch)
        except Exception:
            ch_i = 0
        if ch_i > 0:
            real = ch_i
    return real


_BV_RE = re.compile(r"\bBV[0-9A-Za-z]{10}\b")
_GH_RE = re.compile(r"(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", re.I)
_LINK_EVIDENCE_TOOLS = {
    "find_surf", "read_web", "browse", "search_web", "read_file", "read_book",
    "read_doc", "recall", "search_memory", "grep", "glob", "look_image",
    "ocr_image", "watch_video", "read_screen",
}


def _link_claims(text: str) -> list:
    """Extract BV IDs and GitHub repo URLs mentioned in the reply."""
    out, seen = [], set()
    for m in _BV_RE.finditer(text or ""):
        raw = m.group(0)
        key = ("bv", raw)
        if key not in seen:
            seen.add(key)
            out.append(("BV ID", key[1], raw))
    for m in _GH_RE.finditer(text or ""):
        owner = m.group(1).strip(".,;:!?)]}>").rstrip(".")
        repo = m.group(2).strip(".,;:!?)]}>").rstrip(".")
        if repo.lower().endswith(".git"):
            repo = repo[:-4]
        if not owner or not repo:
            continue
        key = ("github", ("github.com/%s/%s" % (owner, repo)).lower())
        if key not in seen:
            seen.add(key)
            out.append(("GitHub URL", key[1], "github.com/%s/%s" % (owner, repo)))
    return out


def _link_evidence(trace, q=""):
    """Collect verified BV IDs and GitHub repos from successful tool outputs and user input."""
    parts = [str(q or "")]
    for t in (trace or []):
        if not isinstance(t, dict):
            continue
        name = str(t.get("name") or "")
        if name and name not in _LINK_EVIDENCE_TOOLS:
            continue
        if not _tool_succeeded(t):
            continue
        parts.append(str(t.get("result") or ""))
        parts.append(str(t.get("evidence") or ""))
    blob = "\n".join(parts)
    bvs = set(_BV_RE.findall(blob))
    ghs = set()
    for m in _GH_RE.finditer(blob):
        owner = m.group(1).strip(".,;:!?)]}>").rstrip(".")
        repo = m.group(2).strip(".,;:!?)]}>").rstrip(".")
        if repo.lower().endswith(".git"):
            repo = repo[:-4]
        if owner and repo:
            ghs.add(("github.com/%s/%s" % (owner, repo)).lower())
    return bvs, ghs


def _factcheck(ans: str, trace, q: str = "") -> str:
    """Run 9 outbound verification checks consuming ToolResult receipts.

    Appends explicit `[Correction: ...]` notes instead of silently rewriting text:
      1. Evidence claim without lookup tool
      2. Weekday/countdown arithmetic mismatch
      3. Empty board claimed as unstarted
      4. File-write claim without verified write receipt
      5. Execution-start claim without successful execution receipt
      6. Reminder claim without active `remind` receipt
      7. Fabricated GitHub/BV link not grounded in turn evidence or user prompt
      8. Outbound-send contradiction (receipt confirms `sent`, reply claims failure)
      9. Book-reading chapter mismatch against `read_book` receipt

    Disable via `XH_FACTCHECK=0`.
    """
    if os.environ.get("XH_FACTCHECK") == "0":
        return ans
    text = str(ans or "")
    if not text:
        return text
    notes = []
    tools = [str((t or {}).get("name") or "") for t in (trace or [])]

    # 1. Evidence claim
    if re.search(r"我(看了|读过|读了|查了|翻过|翻到)(你的|你那份|那张|那个文件|日记|记录)", text):
        if not any(n in tools for n in (
            "read_file", "read_book", "read_doc", "recall",
            "search_memory", "look_image", "ocr_image",
            "watch_video", "video_frames", "grep", "glob",
        )):
            notes.append("[Correction: no file/log lookup tool was actually called this turn.]")

    # 2. Date arithmetic
    m = re.search(r"(还剩|还有)\s*([0-9一两三四五六七八九十]+)\s*天", text)
    w = re.search(r"周([一二三四五六日天])", text)
    if m and w:
        try:
            cn = "零一两三四五六七八九十"
            raw = m.group(2)
            n = int(raw) if raw.isdigit() else next((i for i, c in enumerate(cn) if c == raw), -1)
            order = "一二三四五六日"
            target = order.index("日" if w.group(1) == "天" else w.group(1))
            today = datetime.now().weekday()
            delta = (target - today) % 7
            if n >= 0 and delta != n:
                notes.append(
                    "[Correction: today is %02d-%02d; %d day(s) until target weekday, not %d.]"
                    % (datetime.now().month, datetime.now().day, delta, n)
                )
        except Exception:
            pass

    # 3. Board state
    try:
        if re.search(r"(一件没|还没开|没开工|都没动|看板上.{0,6}(空|没))", text):
            from companion import board as _B
            _c = _B.connect()
            open_n = sum(1 for r in _c.execute("SELECT status FROM items").fetchall() if r[0] != "done")
            _c.close()
            if open_n == 0:
                notes.append("[Correction: all tasks on the board are already completed.]")
    except Exception:
        pass

    # 4. File write
    write_flagged = False
    if _claims_file_write(text, trace):
        if not _write_claim_ok(text, trace):
            write_flagged = True
            if _has_failed_write(trace):
                notes.append("[Correction: the file write did not succeed; nothing was saved to disk.]")
            elif _has_propose_only(trace):
                notes.append("[Correction: only an edit proposal was created; disk write requires confirmation + apply_edit.]")
            else:
                notes.append("[Correction: no file write tool succeeded this turn; nothing has been written to disk.]")

    # 5. Execution start
    if not write_flagged and _START_CLAIM_RE.search(text) and not _START_COND_RE.search(text):
        if not _has_real_execution(trace):
            if _has_pending_queued(trace):
                notes.append("[Correction: the command is only queued for approval and has not started running.]")
            else:
                notes.append("[Correction: no command or execution tool actually ran successfully this turn.]")

    # 6. Reminder scheduling
    if _claims_remind_set(text, q):
        if not _has_real_remind(trace):
            if _has_self_schedule_only(trace):
                notes.append("[Correction: only a background self-schedule was created, not a real user reminder.]")
            else:
                notes.append("[Correction: no reminder was actually scheduled in the task store this turn.]")

    # 7. Links
    claims = _link_claims(text)
    if claims:
        bvs, ghs = _link_evidence(trace, q)
        bad_links = []
        for kind, key, shown in claims:
            if kind in ("bv", "BV ID") and key not in bvs:
                bad_links.append(shown)
            elif kind.lower().startswith("github") and key not in ghs:
                bad_links.append(shown)
        if bad_links:
            notes.append(
                "[Correction: link(s) (%s) did not appear in any verified tool output or user message this turn.]"
                % ", ".join(bad_links[:3])
            )

    # 8. Outbound-send contradiction
    sent_conflicts = _sent_tools_conflict(text, trace)
    if sent_conflicts:
        if "send_sticker" in sent_conflicts:
            notes.append("[Correction: send_sticker actually succeeded (effect=sent) this turn.]")
        if "notify_send" in sent_conflicts or "wechat_send" in sent_conflicts:
            notes.append("[Correction: outbound message actually succeeded (effect=sent) this turn.]")

    # 9. Book-reading chapter grounding
    real_ch = _read_book_progress(trace)
    if real_ch > 0:
        bad_chs = _bad_chapter_claims(text, real_ch)
        if bad_chs:
            notes.append(
                "[Correction: verified reading progress is chapter %d, not chapter %d.]"
                % (real_ch, bad_chs[0][1])
            )

    if not notes:
        return text
    return text.rstrip() + "\n" + "".join(notes)
