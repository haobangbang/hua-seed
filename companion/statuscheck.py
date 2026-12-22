#!/usr/bin/env python3
"""说话前的状态核对：别拿已经完工的事催人（2026-11-10）。

**事故**：15:09 她主动发"示例项目A的片子明天就是周三了，你要是熬，我陪着"。
那片子 10-29 就交了，她记忆里"早已交付"有 10 条；但旧催促（"周三一定要交""今晚必须做完"）
也在库里，靠 importance 排序被顶上来，这条消息就这么发出去了。

这个模块给"主动说话"前加一道核对：
- 只有话里带**期限/催促**的意思才查（避免每句话都查一遍、花冤枉钱）；
- 用她自己的记忆检索这句话，如果回来的条目里有"已交付/完工/作废/别再提"，
  就**判定为旧账**，这条话**不发**（写进日志说明为什么）。

保守优先：宁可少说一句，也不拿交过的东西催他。
"""
from __future__ import annotations

import re

# 带这些词才算"在催/在提期限"
CLAIM_WORDS = ("要交", "交片", "截止", "必须", "赶", "熬", "还剩", "进度", "待办",
               "周三", "明天", "今晚", "做完", "交上去", "片子", "催",
               # 2026-11-12：08:07 那条"三个活加ESH是不是都压到昨晚才收尾"没被拦住——
               # "收尾/压到/什么情况"这些也是在问进度，补进来。
               "收尾", "压到", "什么情况", "还没", "完事", "干完", "忙完")
# 提到这些项目名，也要核一遍状态（它们全都完工了）
PROJECT_WORDS = ("示例项目A", "ESH", "联合国", "商学院", "盖世", "车展", "口播", "幕课", "慕课")
# 回来的记忆里有这些词，说明这事已经完了/作废了
DONE_WORDS = ("已交付", "已提交", "早已", "完工", "作废", "别再提", "已完成", "完成交付",
              "都完成了", "不用再提", "别再翻")


def looks_like_claim(text: str) -> bool:
    t = str(text or "")
    return any(w in t for w in CLAIM_WORDS) or any(w in t for w in PROJECT_WORDS)


def contradicted(text: str) -> str:
    """这句话在拿"已经完工"的事催吗？返回那条记忆（冲突）或空串。"""
    t = str(text or "")
    if not looks_like_claim(t):
        return ""
    subjects = [w for w in PROJECT_WORDS if w in t]
    # ① 先拿整句搜；② 还不行就按"项目名 + 完结"直接搜一条作准的
    queries = [t[:120]] + [s + " 完工 交付" for s in subjects]
    for q in queries:
        try:
            from companion import memory_search as MS
            hits = MS.search(q, n=4) or ""
        except Exception:
            continue
        for line in hits.splitlines():
            s2 = line.strip()
            if not s2 or not any(w in s2 for w in DONE_WORDS):
                continue
            if subjects and any(sub in s2 for sub in subjects):
                return s2[:200]
            if not subjects and any(w in t for w in ("收尾", "压到", "什么情况", "进度")):
                return s2[:200]
    return ""


def main() -> int:
    import sys
    for t in sys.argv[1:]:
        c = contradicted(t)
        print(("旧账：" + c) if c else "可以发")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
def main() -> int:
    import sys
    for t in sys.argv[1:]:
        c = contradicted(t)
        print(("旧账：" + c) if c else "可以发")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
