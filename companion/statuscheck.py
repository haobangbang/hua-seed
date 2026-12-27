#!/usr/bin/env python3
"""说话前的状态核对：别拿已经完工或作罢的事催人（通用 2-gram + 只读 SQLite 兜底）。

- 只有话里带期限/催促的意思才查；
- 先走记忆检索，再直查 SQLite 活跃非 system 域中含终结词的记录；
- 提取通用主题 2-gram（排除纯数字日期碎片），不硬编码私有项目名。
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
)

PROJECT_WORDS: tuple = ()

DONE_WORDS = (
    "已交付", "已提交", "早已", "完工", "作废", "别再提", "已完成", "完成交付",
    "都完成了", "不用再提", "别再翻",
    "作罢", "不用了", "不再提", "明年再说", "已取消", "取消了", "没抢到",
    "已经结束", "已结束",
)

SELF_ACK_WORDS = (
    "作罢", "不用了", "不再提", "早作罢", "翻旧账", "我多嘴", "不该提", "嘴硬", "张口就翻出", "又翻出",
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


def topic_bigrams(text: str) -> Set[str]:
    """提取文本中的通用主题词（中文 2-gram + 非纯数字英文 token）。"""
    s = str(text or "")
    for p in _STOP_PHRASES:
        s = s.replace(p, " ")
    out: Set[str] = set()
    for seg in _ZH_SEG_RE.findall(s):
        if len(seg) >= 2:
            for i in range(len(seg) - 1):
                out.add(seg[i:i + 2])
    for tok in _EN_TOK_RE.findall(s):
        out.add(tok.lower())
    return out


def looks_like_claim(text: str, project_words: Optional[Iterable[str]] = None) -> bool:
    t = str(text or "")
    pws = tuple(project_words) if project_words is not None else PROJECT_WORDS
    return any(w in t for w in CLAIM_WORDS) or any(w in t for w in pws)


def _line_matches_done(t: str, t_grams: Set[str], subjects: list, s2: str) -> bool:
    if not s2 or not any(w in s2 for w in DONE_WORDS):
        return False
    if subjects and any(sub in s2 for sub in subjects):
        return True
    if t_grams and len(t_grams & topic_bigrams(s2)) >= 2:
        return True
    if not subjects and any(w in t for w in ("收尾", "压到", "什么情况", "进度")):
        return True
    return False


def contradicted(text: str, db_path=None, project_words: Optional[Iterable[str]] = None) -> str:
    """这句话在拿"已经完工/作罢/取消"的事催吗？返回那条记忆（冲突）或空串。"""
    t = str(text or "")
    pws = tuple(project_words) if project_words is not None else PROJECT_WORDS
    if not looks_like_claim(t, pws) or any(w in t for w in SELF_ACK_WORDS):
        return ""
    subjects = [w for w in pws if w in t]
    t_grams = topic_bigrams(t)

    # 通道 A：默认走 companion.memory 检索
    if db_path is None:
        try:
            from companion import memory as M
            queries = [t[:120]] + [s + " 完工 交付" for s in subjects]
            for q in queries:
                for row in (M.search(q, limit=4) or []):
                    s2 = str(row.get("text") or "").strip()
                    if _line_matches_done(t, t_grams, subjects, s2):
                        return s2[:200]
        except Exception:
            pass

    # 通道 B：直查 SQLite 闭环记忆兜底（只读模式，不写库）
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
                done_sql = " OR ".join("text LIKE ?" for _ in DONE_WORDS)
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
        print(("旧账：" + c) if c else "可以发")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
