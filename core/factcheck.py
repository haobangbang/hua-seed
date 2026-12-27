#!/usr/bin/env python3
"""hua-seed（花种） · 说话前事实核查与证据门槛（支持 ToolResult 结构化回执）。"""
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
    """检查是否在不查网的情况下报新闻细节。"""
    a = ans or ""
    hits = [m for m in NEWS_MARKS if m in a]
    if len(hits) >= 2 and len(a) <= 400:
        return hits
    return []


def _cn_number(s: str) -> int:
    """中文数字 -> 整数（第十四章 / 三百二十一 / 21）。"""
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
    """回复中声明的「看到第X章」与真实进度对比（差 3 章以上算没依据）。"""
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
    return out


def _bad_time_claims(ans: str, now_hour: int) -> list:
    """回复中提到的具体钟点与当前小时差太远 -> 返回对不上的说法。"""
    bad = []
    for m in re.finditer(r"(?:现在|已经|都|快到|快|马上|眼看)\s*([零一二三四五六七八九十两0-9]{1,2})\s*点", ans):
        h = _cn2int(m.group(1))
        if h < 0:
            continue
        cands = [h, h + 12]
        if min(abs(c - now_hour) for c in cands) > 2:
            bad.append(m.group(0))
    return bad


_USER_PAST_RE = re.compile(r"你(?:之前)?(?:那天|昨天|前两天|前几天)")
_PAST_DAY_SLIP_RE = re.compile(r"(?:我那天|那天|昨天|前两天|前几天|之前那天)")
_WEB_ANAPHORA_RE = re.compile(
    r"(?:翻它|看它|点开它|读它|扫到它|翻的时候|看的时候|点开的时候|读的时候|扫到的时候|那页|这页|这个项目|这个仓库|这份\s*README|这篇\s*README|README)",
    re.I,
)
_WEB_FAIL_CTX_RE = re.compile(r"(?:打不开|没打开|连不上|进不去|没看成|没刷出来|加载不出来|没出来)")


def _bad_today_web_time_claims(ans: str, today_web_keywords, used_web_this_turn: bool = False) -> list:
    """检测是否把今天刚看过的网页说成「我那天/昨天/前两天」（窄范围防误伤）。"""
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
    "【未执行】", "没有待批准", "已经挂了待批", "（要你点头）", "（运行模式限制）",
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
    r"|我(?:已|已经|刚|刚刚)?新建了.{0,20}(?:文件|文档|规则|档案|\.(?:md|txt|py|json|yaml)))"
)
_WRITE_CTX_RE = re.compile(r"(?:文件|文档|落盘|\.(?:md|txt|py|json|yaml))")
_WRITE_LOOSE_RE = re.compile(
    r"(?:改好了|已经改好|已经改完|已经写好了|写进去了?|已保存|保存好了|已经保存|已经写入|已写入"
    r"|那就写进|这就写进|已经写进|我新建了)"
)
_WRITE_COND_RE = re.compile(
    r"(还没写|没有写|没写进|没写成|没落盘|还没落盘|未写入|没有写入|不存在|还没存在"
    r"|等你点头|你点头我就|你点头后|先给你看|给你过一眼|只是提案|生成了提案|先提了.{0,4}提案"
    r"|待批|只是草稿|还是草稿|草稿阶段|先不写|我不写)"
)


def _claims_file_write(text: str, trace) -> bool:
    """判断回复是否宣称已把内容落盘写入文件（两档判定，防日常闲聊与记忆保存误伤）。"""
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
    r".{0,10}(?:(?:准点|按时|我会|会|就)?(?:喊你一声|叫你一声|准点叫你|准点喊你|提醒你|发消息(?:喊|叫|提醒)你))))"
)
_REMIND_TASK_ONLY_RE = re.compile(r"(?:定好了?|排好了?|排上了?|约好了?).{0,8}任务\s*#?\d+")
_REMIND_Q_RE = re.compile(r"提醒|喊我|叫我|闹钟")
_REMIND_COND_RE = re.compile(
    r"(还没定|没有定|没定好|没定上|没定成|没排上|排不了|定不了|没创建|还没创建|看不到提醒|没有提醒工具"
    r"|要不要我|需要我|让我定|如果你要|你让我|已经取消|取消了|之前定过|早就定过|昨天定过|昨晚定过|上次定过)"
)
_REMIND_OK_MARKS = ("已定好提醒", "已修改提醒", "已添加提醒", "这条提醒已经定过了")


def _tool_succeeded(t: dict) -> bool:
    """工具返回是否成功；有 status 时只信 status=ok，旧格式回退文案判断。"""
    st = t.get("status")
    if st is not None:
        return st == "ok"
    res = str(t.get("result") or "")
    if any(m in res for m in _UNEXEC_MARKS):
        return False
    return not res.startswith(("工具出错了", "跑失败了", "越界了", "（运行模式限制）"))


def _has_real_remind(trace) -> bool:
    """按本轮最后有效状态判定：优先消费 ToolResult 结构化 effect/target_id，旧格式回退文案。"""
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
                if "已取消提醒" in res or res.startswith("已取消"):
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
    """本轮是否调用了 self_schedule 但没有真正建 remind。"""
    return any(isinstance(t, dict) and str(t.get("name") or "") == "self_schedule" for t in (trace or []))


def _claims_remind_set(text: str, q: str = "") -> bool:
    """判断回复是否宣称已定好准点提醒或承诺到点喊用户。"""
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
    """按目标匹配写盘结果：A 成功不能给 B 失败背书。"""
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
    """本轮是否有 propose_edit 提案生成且没有成功写盘。"""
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
    """本轮是否尝试过 apply_edit / write_file 但未成功。"""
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
    """本轮 trace 中是否存在至少一条真正执行成功的动手类工具。"""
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
    r"(?:现在|目前|这会儿|暂时|刚才)?(?:发不出去|发不了|没发出去|没能发出去|发不出)"
)
_SEND_FAIL_COND_RE = re.compile(
    r"(?:不是发不出去|不是发不了|已经发出去了|刚发出去了|发出去了|以前发不出去|之前发不出去|之前发不了|要是发不出去|如果发不出去)"
)


def _sent_tools_conflict(text: str, trace) -> list:
    """检测外发工具已确认 sent，但回复却声称发不出去的自相矛盾。"""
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
            if res.startswith("表情包发出去了：") or "已发送" in res:
                last_state[name] = "sent"
            elif "图先排着队" in res or "已排队" in res:
                last_state[name] = "queued"
            elif not _tool_succeeded(t) or res.startswith(("发图失败", "没发出去", "发送失败")):
                last_state[name] = "failed"
    if any(st in ("failed", "queued") for st in last_state.values()):
        return []
    return [name for name, st in last_state.items() if st == "sent"]


def _read_book_progress(trace) -> int:
    """提取本轮 read_book 回执中的真实阅读章号（>0 表示本轮确实翻过书）。"""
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
    """回复里的 BV 号 / GitHub 仓库链接，返回 [(类型, 去重键, 展示名)]。"""
    out, seen = [], set()
    for m in _BV_RE.finditer(text or ""):
        raw = m.group(0)
        key = ("bv", raw)
        if key not in seen:
            seen.add(key)
            out.append(("BV 号", key[1], raw))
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
            out.append(("GitHub 地址", key[1], "github.com/%s/%s" % (owner, repo)))
    return out


def _link_evidence(trace, q=""):
    """可用来核对链接的本轮证据：只采信成功工具返回；返回 (BV集合, owner/repo集合)。"""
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
    """说话前的九道核对（消费 ToolResult 结构化回执）。

      1. 凭据类：说"我看了/我查了/我读了"，但本轮没有对应工具；
      2. 日期类：「还剩 N 天」配着「周X」按今天核算；
      3. 状态类：看板为空却称没动/没开；
      4. 写盘类：声称已写盘/保存，但本轮无成功写盘回执；
      5. 开工类：声称正在提取/开跑，但本轮无成功执行回执；
      6. 提醒类：声称定好了提醒，但本轮无有效 remind 创建回执；
      7. 链接类：BV 号 / GitHub 地址必须出现在本轮证据或用户原话中；
      8. 外发冲突：send_sticker / notify_send / wechat_send 已确认 sent，回复却称发不出去；
      9. 阅读章节：本轮有 read_book 回执时，章节号必须与真实进度一致。
    开关：XH_FACTCHECK=0 一键关掉。
    """
    if os.environ.get("XH_FACTCHECK") == "0":
        return ans
    text = str(ans or "")
    if not text:
        return text
    notes = []
    tools = [str((t or {}).get("name") or "") for t in (trace or [])]

    # 1. 凭据类
    if re.search(r"我(看了|读过|读了|查了|翻过|翻到)(你的|你那份|那张|那个文件|日记|记录)", text):
        if not any(n in tools for n in (
            "read_file", "read_book", "read_doc", "recall",
            "search_memory", "look_image", "ocr_image",
            "watch_video", "video_frames", "grep", "glob",
        )):
            notes.append("（更正：这一轮我没有真的去看/查，是我凭印象说的。）")

    # 2. 日期类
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
                    "（更正：今天是 %d月%d日 周%s，到周%s还有 %d 天，不是 %d 天。）"
                    % (
                        datetime.now().month, datetime.now().day,
                        "一二三四五六日"[today], "一二三四五六日"[target], delta, n,
                    )
                )
        except Exception:
            pass

    # 3. 状态类
    try:
        if re.search(r"(一件没|还没开|没开工|都没动|看板上.{0,6}(空|没))", text):
            from companion import board as _B
            _c = _B.connect()
            open_n = sum(1 for r in _c.execute("SELECT status FROM items").fetchall() if r[0] != "done")
            _c.close()
            if open_n == 0:
                notes.append("（更正：任务表里那几件都已经做完了，没有在办的事。）")
    except Exception:
        pass

    # 4. 写盘类
    write_flagged = False
    if _claims_file_write(text, trace):
        if not _write_claim_ok(text, trace):
            write_flagged = True
            if _has_failed_write(trace):
                notes.append("（更正：刚才的写盘操作其实没有成功，文件还没真正写入磁盘，请别当成已经保存好了。）")
            elif _has_propose_only(trace):
                notes.append("（更正：刚才只生成了改动提案，文件还没真正落盘；等你回「可以」确认并由 apply_edit 执行成功后才会写入。）")
            else:
                notes.append("（更正：这一轮其实还没有真正把内容写入文件——目前尚未落盘，需要生成提案并确认写入。）")

    # 5. 开工类
    if not write_flagged and _START_CLAIM_RE.search(text) and not _START_COND_RE.search(text):
        if not _has_real_execution(trace):
            if _has_pending_queued(trace):
                notes.append("（更正：刚才的命令只是挂进了待批，还没真正开跑；等你回「可以」确认后才会执行。）")
            else:
                notes.append("（更正：刚才其实还没有任何命令或任务真正跑起来——没有执行成功记录，先别等，我把具体步骤挂好等你确认再跑。）")

    # 6. 提醒类
    if _claims_remind_set(text, q):
        if not _has_real_remind(trace):
            if _has_self_schedule_only(trace):
                notes.append("（更正：刚才只排了后台自约任务，并没有真正创建定时提醒，到点不会主动通知你；必须用 remind 工具才算定好准点提醒。）")
            else:
                notes.append("（更正：这一轮并没有真正创建定时提醒任务——系统里目前还没为你排上这条准点提醒，请别以为已经定好了。）")

    # 7. 链接类
    claims = _link_claims(text)
    if claims:
        bvs, ghs = _link_evidence(trace, q)
        bad_links = []
        for kind, key, shown in claims:
            if kind in ("bv", "BV 号") and key not in bvs:
                bad_links.append(shown)
            elif kind.lower().startswith("github") and key not in ghs:
                bad_links.append(shown)
        if bad_links:
            notes.append(
                "（更正：刚才提到的链接（%s）没有在本轮查到的记录或资料里出现过，像是自己编的；"
                "没存下链接就直说「没存下链接」，别照着猜的地址去找。）" % "、".join(bad_links[:3])
            )

    # 8. 外发结果冲突
    sent_conflicts = _sent_tools_conflict(text, trace)
    if sent_conflicts:
        if "send_sticker" in sent_conflicts:
            notes.append("（更正：这一轮其实已经成功把表情包发出去了，并不是没发出去。）")
        if "notify_send" in sent_conflicts or "wechat_send" in sent_conflicts:
            notes.append("（更正：这一轮外发消息其实已经成功发出去了，并不是没发出去。）")

    # 9. 阅读章节核对
    real_ch = _read_book_progress(trace)
    if real_ch > 0:
        bad_chs = _bad_chapter_claims(text, real_ch)
        if bad_chs:
            notes.append(
                "（更正：这一轮实际翻到第 %d 章，不是第 %d 章。）" % (real_ch, bad_chs[0][1])
            )

    if not notes:
        return text
    return text.rstrip() + "\n" + "".join(notes)
