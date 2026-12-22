#!/usr/bin/env python3
"""hua-seed（花种） · 说话前事实核查与证据门槛。"""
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
    """她是不是在报新闻细节（这类最容易编：谁说了什么、谁发了声明、哪家停了转播）。"""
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
    """她说"看到第X章"这种进度时，跟真的进度对一下（差 3 章以上算没依据）。"""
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
    """她说的时间跟现在差太远 -> 认为没依据。返回对不上的那些说法。"""
    bad = []
    for m in re.finditer(r"(?:现在|已经|都|快到|快|马上|眼看)\s*([零一二三四五六七八九十两0-9]{1,2})\s*点", ans):
        h = _cn2int(m.group(1))
        if h < 0:
            continue
        cands = [h, h + 12]
        if min(abs(c - now_hour) for c in cands) > 2:
            bad.append(m.group(0))
    return bad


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
    r"|(?:到点(?:前)?(?:我会|会|就|再)?(?:喊你|叫你|提醒你|发消息(?:喊|叫|提醒)你|发微信(?:喊|叫|提醒)你|通知你))"
    r"|(?:(?:今晚|明早|明天|后天|每天|每周[一二三四五六日天]?|半个?小时以?后|\d{1,3}\s*分钟?以?后|\d{1,2}\s*[:：点]\s*\d{0,2})"
    r".{0,10}(?:(?:准点|按时|我会|会|就)?(?:喊你一声|叫你一声|准点叫你|准点喊你|提醒你|发消息(?:喊|叫|提醒)你|发微信(?:喊|叫|提醒)你))))"
)
_REMIND_TASK_ONLY_RE = re.compile(r"(?:定好了?|排好了?|排上了?|约好了?).{0,8}任务\s*#?\d+")
_REMIND_Q_RE = re.compile(r"提醒|喊我|叫我|闹钟")
_REMIND_COND_RE = re.compile(
    r"(还没定|没有定|没定好|没定上|没定成|没排上|排不了|定不了|没创建|还没创建|看不到提醒|没有提醒工具"
    r"|要不要我|需要我|让我定|如果你要|你让我|已经取消|取消了|之前定过|早就定过|昨天定过|昨晚定过|上次定过)"
)
_REMIND_OK_MARKS = ("已定好提醒", "已定好微信提醒", "已修改提醒", "这条提醒已经定过了")


def _has_real_remind(trace) -> bool:
    """本轮 trace 中是否存在至少一条真正创建/修改成功的 remind 工具调用（list/cancel 不算）。"""
    for t in (trace or []):
        if not isinstance(t, dict):
            continue
        if str(t.get("name") or "") != "remind":
            continue
        args = t.get("args") if isinstance(t.get("args"), dict) else {}
        act = str(args.get("action") or "add").strip().lower()
        if act in ("list", "cancel"):
            continue
        st = t.get("status")
        if st is not None and st != "ok":
            continue
        res = str(t.get("result") or "")
        if any(m in res for m in _REMIND_OK_MARKS):
            return True
    return False


def _has_self_schedule_only(trace) -> bool:
    """本轮是否调用了 self_schedule 但没有真正建 remind。"""
    return any(isinstance(t, dict) and str(t.get("name") or "") == "self_schedule" for t in (trace or []))


def _claims_remind_set(text: str, q: str = "") -> bool:
    """判断回复是否宣称已定好准点提醒或承诺到点喊用户（排除否定/询问/回忆及普通排读书）。"""
    if _REMIND_COND_RE.search(text):
        return False
    if _REMIND_CLAIM_RE.search(text):
        return True
    if _REMIND_Q_RE.search(str(q or "")) and _REMIND_TASK_ONLY_RE.search(text):
        return True
    return False


def _has_real_write(trace) -> bool:
    """本轮 trace 中是否存在至少一条真正写盘成功的工具（propose_edit 只算提案，不算写盘）。"""
    for t in (trace or []):
        if not isinstance(t, dict):
            continue
        if str(t.get("name") or "") not in _WRITE_TOOLS:
            continue
        st = t.get("status")
        if st is not None:
            if st == "ok":
                return True
            continue
        res = str(t.get("result") or "")
        if any(m in res for m in _UNEXEC_MARKS):
            continue
        if res.startswith(("工具出错了", "跑失败了", "越界了")):
            continue
        return True
    return False


def _has_propose_only(trace) -> bool:
    """本轮是否有 propose_edit 提案生成且没有成功写盘。"""
    for t in (trace or []):
        if not isinstance(t, dict):
            continue
        if str(t.get("name") or "") != "propose_edit":
            continue
        st = t.get("status")
        if st is None or st == "ok":
            return True
    return False


def _has_failed_write(trace) -> bool:
    """本轮是否尝试过 apply_edit / write_file 但未成功。"""
    for t in (trace or []):
        if not isinstance(t, dict):
            continue
        if str(t.get("name") or "") not in _WRITE_TOOLS:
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
        if not isinstance(t, dict):
            continue
        if str(t.get("name") or "") not in _EXEC_TOOLS:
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
        if isinstance(t, dict) and "已经挂了待批" in str(t.get("result") or ""):
            return True
    return False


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
        key = ("bv", raw.lower())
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


def _link_evidence(trace, q="") -> str:
    """可用来核对链接的本轮证据：用户原话 + 读/搜/冲浪工具的返回（含未截断证据）。"""
    parts = [str(q or "")]
    for t in (trace or []):
        if not isinstance(t, dict):
            continue
        name = str(t.get("name") or "")
        if name and name not in _LINK_EVIDENCE_TOOLS:
            continue
        parts.append(str(t.get("result") or ""))
        parts.append(str(t.get("evidence") or ""))
    return "\n".join(parts).lower()


def _factcheck(ans: str, trace, q: str = "") -> str:
    """说话前的六道核对（P0.7 第二层 + 假开工 + 假写盘 + 假提醒承诺硬拦截）。

    只在她话里出现可核对的六类时补一句「更正：…」，不改她原话：
      1. 凭据类：说"我看了/我查了/我读了"，但这一轮没有对应工具 -> 补一句没查过；
      2. 日期类：「还剩 N 天」配着「周X」-> 按今天算一遍，对不上就改正；
      3. 状态类：看板上没有任何在办的事，她还在说"看板没动/一件没开" -> 说清都做完了；
      4. 写盘类：说"新建了/写进文件了/已保存/改好了"，但本轮没有成功的真实写盘工具 -> 明确更正尚未落盘；
      5. 开工类：说"我现在开始提取/正在转/已经开跑"，但本轮没有任何动手工具真正执行成功 -> 明确更正还没跑起来；
      6. 提醒类：说"定好了任务/到点喊你"，但本轮没有成功创建 remind 任务 -> 明确更正没排上真提醒。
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

    # 2. 日期类：「还剩 N 天」和「周X」同时出现时，按今天算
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

    # 3. 状态类：看板上没有在办的事，她还在说"没动/没开"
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

    # 4. 写盘类（2026-12-22）：声称"新建了/写进去了/已保存/那就写进/改好了"，但本轮没有成功的真实写盘工具
    write_flagged = False
    if _claims_file_write(text, trace):
        if not _has_real_write(trace):
            write_flagged = True
            if _has_failed_write(trace):
                notes.append("（更正：刚才的写盘操作其实没有成功，文件还没真正写入磁盘，请别当成已经保存好了。）")
            elif _has_propose_only(trace):
                notes.append("（更正：刚才只生成了改动提案，文件还没真正落盘；等你回「可以」确认并由 apply_edit 执行成功后才会写入。）")
            else:
                notes.append("（更正：这一轮其实还没有真正把内容写入文件——目前尚未落盘，需要生成提案并确认写入。）")

    # 5. 开工类（2026-12-20）：声称"我现在开始提取/正在转/已经开跑"，但本轮没有任何动手工具真正执行成功
    if not write_flagged and _START_CLAIM_RE.search(text) and not _START_COND_RE.search(text):
        if not _has_real_execution(trace):
            if _has_pending_queued(trace):
                notes.append("（更正：刚才的命令只是挂进了待批，还没真正开跑；等你回「可以」确认后才会执行。）")
            else:
                notes.append("（更正：刚才其实还没有任何命令或任务真正跑起来——没有执行成功记录，先别等，我把具体步骤挂好等你确认再跑。）")

    # 6. 提醒类（2026-12-22 #260 事故）：声称"定好了提醒/到点喊你"，但本轮没有成功创建 remind
    if _claims_remind_set(text, q):
        if not _has_real_remind(trace):
            if _has_self_schedule_only(trace):
                notes.append("（更正：刚才只排了后台自约任务，并没有真正创建提醒，到点不会通知你；必须用 remind 工具才算定好准点提醒。）")
            else:
                notes.append("（更正：这一轮并没有真正创建提醒任务——系统里目前还没为你排上这条准点提醒，请别以为已经定好了。）")

    # 7. 链接类（2026-12-22）：BV 号 / GitHub 仓库地址必须在本轮资料或用户原话里真实出现过
    claims = _link_claims(text)
    if claims:
        evidence = _link_evidence(trace, q)
        bad_links = [shown for _kind, key, shown in claims if key not in evidence]
        if bad_links:
            notes.append(
                "（更正：刚才提到的链接（%s）没有在本轮查到的记录或资料里出现过，像是自己编的；"
                "没存下链接就直说「没存下链接」，别照着猜的地址去找。）" % "、".join(bad_links[:3])
            )

    if not notes:
        return text
    return text.rstrip() + "\n" + "".join(notes)
