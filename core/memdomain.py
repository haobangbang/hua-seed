#!/usr/bin/env python3
"""记忆分域：她的记忆里，「人与伙伴的关系记忆」和「工程运维日志」不是一类东西。

真实运行教训：工程运维/评审日志若混进对话记忆，会污染 AI 伙伴的自我认知
开发任务被写进每轮注入的工作记忆摘要。她的自我认知里混着运维日志。

规则：
- `relation`（默认）：主人、他的活、你们的约定、她的脾气与毛病 —— 进提示词
- `system`：运维助手的运维 / 代码评审 / commit / 版本号 / 实现细节 —— **永不进提示词**，
  原文归档到 `data/system_events.jsonl`，想查的时候有人能查，她看不见
- 计划里还留了一个 `ops`（她干活用的工具与项目），等有稳定判据再加，现在一律 relation

注意：**提到「运维助手」不算串味**——"讨论某个助手的名字"是正经记忆；
串味是运维工单跑进她的人格（评审、落盘、版本号、实现细节）。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVENTS = ROOT / "data" / "system_events.jsonl"

# 出现这些就当成运维助手的运维/评审/代码文件内容（2026-12-22 收窄）。
# 不再把 readme/脚本/接口/部署/提示词/token/gpu/缓存/数据库等通用技术词当串味：
# 她分享开源项目、AI 技术趣闻时，这些词都可能正常出现。
DEV = ["commit", "compact", "版本号", "代码评审", "二审", "data/compact",
       ".py", "server.py", "pytest", "重构", "migration", "函数签名",
       "评审意见", "改完这版", "评审单",
       "run_cmd", "run_python", "backfill", "wal", "安全闸", "系统提示词",
       "提示词里", "天记", "告警"]
# 常见工单编号示例：1025-001329
CODE_ID = re.compile(r"\d{4}-\d{6}")

TIME_RE = re.compile(r"(今天|现在|目前)[^。；\n]{0,8}\d{1,2}[:：]\d{2}|该说(早安|晚安|上午好)")
# 2026-11-29：相对时间词进「要点」会过时——11-27 的「今天去示例城市」到 11-29 还被当成今天。
REL_RE = re.compile(r"(今天|昨天|昨晚|明天|今早|今晚|明早|上午|下午|中午|晚上)")



def _custom_dev_words() -> list:
    p = ROOT / "data" / "domain_rules.json"
    if not p.exists():
        return []
    try:
        d = json.loads(p.read_text("utf-8"))
        words = d.get("system_keywords") or []
        return [str(w) for w in words if str(w).strip()]
    except Exception:
        return []

def system_hit(text: str) -> str:
    """返回命中的运维特征词/单号；没有命中返回空串。"""
    t = (text or "").lower()
    if not t:
        return ""
    if CODE_ID.search(t):
        return CODE_ID.search(t).group(0)
    for w in list(DEV) + _custom_dev_words():
        if w.lower() in t:
            return w
    return ""


def is_system(text: str) -> bool:
    return bool(system_hit(text))


def classify(text: str, source: str = "") -> str:
    """给一条记忆定域。"""
    return "system" if (is_system(text) or is_system(source)) else "relation"


_ALLOWED_ORDERS = frozenset({"id DESC", "id ASC", "importance DESC", "importance DESC, id"})
_EXPIRED_REL_RE = re.compile(r"(今晚|今天|明天|明晚|今早|昨晚|明早|这会儿|待会儿|马上)")
_DURABLE_TIME_RE = re.compile(r"(每天|每周|每月|每年|以后|长期|一直|永远|作罢|已完结|不再提)")
_DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")


def query_relation_texts(
    db_path,
    where_extra: str = "",
    order_by: str = "id DESC",
    limit: int = 12,
    include_date: bool = False,
    skip_expired_relative_days: int = 0,
    now_dt=None,
) -> list:
    """只读查询非 system 域记忆文本（供检索回退与 thinker 共用）。

    1. 有 domain 列时在 SQL 层直接排除 domain='system'；
    2. 无论新老库，取回后均再过一遍 classify(text, source) != 'system'；
    3. include_date=True 时在文本前加 [YYYY-MM-DD] 日期前缀；
    4. skip_expired_relative_days > 0 时跳过已过期的一次性相对时间承诺。
    """
    import sqlite3
    from datetime import date, datetime
    limit = int(limit)
    if limit <= 0:
        return []
    order_sql = order_by if order_by in _ALLOWED_ORDERS else "id DESC"
    p = Path(db_path)
    if not p.exists():
        return []
    skip_days = int(skip_expired_relative_days or 0)
    if now_dt is None:
        today_d = datetime.now().date()
    elif isinstance(now_dt, datetime):
        today_d = now_dt.date()
    elif isinstance(now_dt, date):
        today_d = now_dt
    else:
        m_now = _DATE_PREFIX_RE.match(str(now_dt).strip())
        today_d = date.fromisoformat(m_now.group(1)) if m_now else datetime.now().date()

    conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(memories)")}
        if "text" not in cols:
            return []
        conds = []
        if "merged_into" in cols:
            conds.append("merged_into IS NULL")
        if where_extra:
            conds.append("(" + where_extra + ")")
        if "domain" in cols:
            conds.append("(domain IS NULL OR domain<>'system')")
        sel_source = "source" if "source" in cols else "''"
        sel_created = "created_at" if "created_at" in cols else "''"
        sel_kind = "kind" if "kind" in cols else "''"
        where_sql = (" WHERE " + " AND ".join(conds)) if conds else ""
        fetch_n = max(limit * 8, 64) if skip_days > 0 else max(limit * 4, 32)
        rows = conn.execute(
            f"SELECT text, {sel_source}, {sel_created}, {sel_kind} FROM memories{where_sql} ORDER BY {order_sql} LIMIT ?",
            (fetch_n,),
        ).fetchall()
    finally:
        conn.close()
    out = []
    for text, source, created_at, kind in rows:
        if text is None:
            continue
        if classify(text, source or "") == "system":
            continue
        m_day = _DATE_PREFIX_RE.match(str(created_at or "").strip())
        day_s = m_day.group(1) if m_day else ""
        if skip_days > 0 and day_s:
            is_promise = (str(kind or "") == "promise") or ("kind" not in cols)
            if is_promise and _EXPIRED_REL_RE.search(text) and not _DURABLE_TIME_RE.search(text):
                try:
                    age_days = (today_d - date.fromisoformat(day_s)).days
                    if age_days >= skip_days:
                        continue
                except ValueError:
                    pass
        out.append(f"[{day_s}] {text}" if (include_date and day_s) else text)
        if len(out) >= limit:
            break
    return out


def ensure_column(conn) -> bool:
    """老库补 domain 列。返回是不是这次补的。"""
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(memories)")]
        if "domain" not in cols:
            conn.execute("ALTER TABLE memories ADD COLUMN domain TEXT NOT NULL DEFAULT 'relation'")
            conn.commit()
            return True
    except Exception:
        pass
    return False


def archive(text: str, kind: str = "system_event", extra: dict | None = None) -> None:
    """把不该进她人格的东西留在看得见的地方（不是删，是挪走）。"""
    EVENTS.parent.mkdir(parents=True, exist_ok=True)
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind, "text": str(text)[:400]}
    if extra:
        rec.update(extra)
    with EVENTS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def archive_system(text: str, source: str = "", extra: dict | None = None) -> None:
    """把系统域记忆写入归档日志（不进入关系记忆库）。"""
    meta = {"source": source} if source else {}
    if extra:
        meta.update(extra)
    archive(text, kind="system_event", extra=meta)


def clean_turns(turns):
    """喂给工作记忆摘要之前：把讲运维/代码的整轮丢掉。返回 (留下的, 丢了几条)。"""
    keep, dropped = [], 0
    drop_next = False
    for role, text in turns:
        if drop_next and role == "assistant":
            dropped += 1
            drop_next = False
            continue
        drop_next = False
        if is_system(text):
            dropped += 1
            drop_next = True          # 它的助手回复也一起丢，别留半截
            continue
        keep.append((role, text))
    return keep, dropped


def clean_facts(facts):
    """模型写完要点之后再筛一遍：运维内容和会过时的时间点都不要。返回 (留下的, 丢了几条)。"""
    keep, dropped = [], 0
    for f in facts or []:
        if is_system(f) or TIME_RE.search(f or "") or REL_RE.search(f or ""):
            dropped += 1
            continue
        keep.append(f)
    return keep, dropped


def stats() -> dict:
    import sqlite3
    out = {}
    try:
        c = sqlite3.connect(ROOT / "data" / "memory.db")
        ensure_column(c)
        for d, n in c.execute("SELECT coalesce(domain,'relation'), count(*) FROM memories "
                              "WHERE merged_into IS NULL GROUP BY 1"):
            out[d] = n
        c.close()
    except Exception as e:
        out["error"] = str(e)
    return out


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "stats":
        print(stats())
    elif len(sys.argv) > 2 and sys.argv[1] == "set":
        # 手动改一条记忆的域：python3 memdomain.py set 158 relation
        import sqlite3
        c = sqlite3.connect(ROOT / "data" / "memory.db")
        ensure_column(c)
        c.execute("UPDATE memories SET domain=? WHERE id=?", (sys.argv[3], int(sys.argv[2])))
        c.commit()
        print("记忆 %s → %s" % (sys.argv[2], sys.argv[3]))
    elif len(sys.argv) > 1 and sys.argv[1] == "system":
        import sqlite3
        c = sqlite3.connect(ROOT / "data" / "memory.db")
        ensure_column(c)
        for i, t in c.execute("SELECT id, substr(text,1,80) FROM memories "
                              "WHERE domain='system' AND merged_into IS NULL ORDER BY id"):
            print("#%d %s" % (i, t))
    elif len(sys.argv) > 1 and sys.argv[1] == "tag":
        # 存量重打标签
        import sqlite3
        c = sqlite3.connect(ROOT / "data" / "memory.db")
        ensure_column(c)
        rows = c.execute("SELECT id, text, source FROM memories WHERE merged_into IS NULL").fetchall()
        moved = 0
        for i, text, source in rows:
            d = classify(text, source or "")
            if d == "system":
                moved += 1
            c.execute("UPDATE memories SET domain=? WHERE id=?", (d, i))
        c.commit()
        c.close()
        print("重打标签：%d 条，其中 system %d 条" % (len(rows), moved))
