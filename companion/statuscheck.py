#!/usr/bin/env python3
"""Pre-send status check: prevent nagging about completed or cancelled tasks.

- Triggers only when a proactive message looks like a deadline/reminder nudge;
- Checks memory search first, then falls back to a read-only SQLite scan of closed/done records;
- Uses generic 2-gram + alphanumeric topic extraction (excluding pure-digit date fragments)
  with zero hardcoded private project names.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Iterable, Optional, Set

CLAIM_WORDS = (
    "要交", "交片", "截止", "必须", "赶", "熬", "还剩", "进度", "待办",
    "周三", "明天", "今晚", "做完", "交上去", "片子", "催",
    "收尾", "压到", "什么情况", "还没", "完事", "干完", "忙完",
    "晚上", "明晚", "九点", "十点", "八点", "几点", "到点", "提前",
    "提醒", "预约", "翻出来", "备好", "抢", "准时", "喊你", "敲你",
    "deadline", "reminder", "tonight", "tomorrow", "don't forget", "due",
)

PROJECT_WORDS: tuple = ()

DONE_WORDS = (
    "已交付", "已提交", "早已", "完工", "作废", "别再提", "已完成", "完成交付",
    "都完成了", "不用再提", "别再翻",
    "作罢", "不用了", "不再提", "明年再说", "已取消", "取消了", "没抢到",
    "已经结束", "已结束",
    "cancelled", "canceled", "completed", "already done", "delivered", "dropped",
)

SELF_ACK_WORDS = (
    "作罢", "不用了", "不再提", "早作罢", "翻旧账", "我多嘴", "不该提", "嘴硬", "张口就翻出", "又翻出",
    "already cancelled", "my bad", "shouldn't have brought up",
)

_STOP_PHRASES = sorted((
    "主人", "今晚", "今天", "明天", "明晚", "昨晚", "昨天", "晚上", "上午", "下午", "凌晨",
    "九点", "十点", "八点", "七点", "几点", "提醒", "发消息", "作罢", "不用了", "不用",
    "不再提", "不再", "明年再说", "明年", "再说", "已经", "以后", "这事", "那事", "件事",
    "一下", "一会儿", "这会儿", "到时候", "到点", "提前", "现在", "刚才", "还是", "不是",
    "就是", "没有", "可以", "不要", "怎么", "什么", "时候", "咱们", "我们", "你们", "自己",
    "觉得", "感觉", "可能", "大概", "应该", "所以", "因为", "但是", "不过", "如果", "要是",
    "虽然", "而且", "然后", "或者", "一直", "一起", "一个", "两个", "三个", "早已交付",
    "已完结", "完结", "已交付", "已取消", "取消了", "完成了", "已完成", "作废", "别再提",
    "不用再提", "答应", "记住了", "记住", "说了", "我说", "你说", "账号", "地址", "收工",
    "缓过来", "手忙脚乱", "的事", "那茬", "那个", "这个", "之前", "刚刚", "真的", "其实",
    "确认完结", "之前关于它的", "催单", "期限", "全部", "不许", "再拿来提", "再拿", "确认", "关于", "它的",
), key=len, reverse=True)
_ZH_SEG_RE = re.compile(r"[\u4e00-\u9fff]+")
_EN_TOK_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{1,}")
_EN_STOP = frozenset({
    "the", "and", "for", "that", "this", "with", "about", "your", "tonight",
    "tomorrow", "today", "reminder", "don", "forget", "cancelled", "canceled",
    "completed", "already", "done", "was", "has", "have", "been",
})


def topic_bigrams(text: str) -> Set[str]:
    """Extract generic topic tokens (Chinese 2-grams + non-numeric English words)."""
    s = str(text or "")
    for p in _STOP_PHRASES:
        s = s.replace(p, " ")
    out: Set[str] = set()
    for seg in _ZH_SEG_RE.findall(s):
        if len(seg) >= 2:
            for i in range(len(seg) - 1):
                out.add(seg[i:i + 2])
    for tok in _EN_TOK_RE.findall(s):
        low = tok.lower()
        if low not in _EN_STOP:
            out.add(low)
    return out


def looks_like_claim(text: str, project_words: Optional[Iterable[str]] = None) -> bool:
    t = str(text or "").lower()
    pws = tuple(project_words) if project_words is not None else PROJECT_WORDS
    return any(w in t for w in CLAIM_WORDS) or any(w.lower() in t for w in pws)


def _line_matches_done(t: str, t_grams: Set[str], subjects: list, s2: str) -> bool:
    s2_low = s2.lower()
    if not s2 or not any(w in s2_low for w in DONE_WORDS):
        return False
    if subjects and any(sub.lower() in s2_low for sub in subjects):
        return True
    if t_grams and len(t_grams & topic_bigrams(s2)) >= 2:
        return True
    if not subjects and any(w in t for w in ("收尾", "压到", "什么情况", "进度")):
        return True
    return False


def contradicted(text: str, db_path=None, project_words: Optional[Iterable[str]] = None) -> str:
    """Return the contradicting closed/cancelled memory text, or empty string if clear."""
    t = str(text or "")
    t_low = t.lower()
    pws = tuple(project_words) if project_words is not None else PROJECT_WORDS
    if not looks_like_claim(t, pws) or any(w in t_low for w in SELF_ACK_WORDS):
        return ""
    subjects = [w for w in pws if w.lower() in t_low]
    t_grams = topic_bigrams(t)

    # Channel A: companion.memory search
    if db_path is None:
        try:
            from companion import memory as M
            queries = [t[:120]] + [s + " done cancelled" for s in subjects]
            for q in queries:
                for row in (M.search(q, limit=4) or []):
                    s2 = str(row.get("text") or "").strip()
                    if _line_matches_done(t, t_grams, subjects, s2):
                        return s2[:200]
        except Exception:
            pass

    # Channel B: read-only SQLite fallback scanning all active non-system closed rows
    if db_path is not None:
        p = Path(db_path)
    else:
        try:
            from companion import memory as M
            p = Path(M.DB)
        except Exception:
            return ""
    if p.exists():
        conn = None
        try:
            conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(memories)")}
            if "text" in cols:
                conds = []
                if "merged_into" in cols:
                    conds.append("merged_into IS NULL")
                if "domain" in cols:
                    conds.append("(domain IS NULL OR domain<>'system')")
                done_sql = " OR ".join("lower(text) LIKE ?" for _ in DONE_WORDS)
                conds.append(f"({done_sql})")
                where_sql = " WHERE " + " AND ".join(conds)
                params = tuple(f"%{w}%" for w in DONE_WORDS)
                rows = conn.execute(
                    f"SELECT text FROM memories{where_sql} ORDER BY id DESC",
                    params,
                ).fetchall()
                for (raw_txt,) in rows:
                    s2 = str(raw_txt or "").strip()
                    if _line_matches_done(t, t_grams, subjects, s2):
                        return s2[:200]
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    return ""


def main() -> int:
    import sys
    for t in sys.argv[1:]:
        c = contradicted(t)
        print(("STALE: " + c) if c else "OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
