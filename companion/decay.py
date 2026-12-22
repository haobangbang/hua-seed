#!/usr/bin/env python3
"""淘汰机制（S7b ⑤，2026-11-13）：只让"寒暄类"退场，不删、可恢复。

**依据**：REM（Amazon + Yale）——存什么、何时取、何时忘都要有规矩。
**第一版只开寒暄类**（主人 2026-11-10 定的顺序），观察两周再考虑扩。

规矩（写死在代码里，不靠模型判断）：
- 只看 `kind` 是 `event` / `fact` 的记忆；
- `importance <= 2`、字数 <= 80、**满 30 天**；
- 带"答应/约定/承诺/生日/规矩/提醒/喜欢/过敏…"这些字的一条都不动（托付和偏好是永久层）；
- 日记/天记（kind=diary）、项目、承诺（kind=promise/project）根本不进这个机制；
- 动作是**搬进 `memories_archived`**，不是删；`tools/memory_restore.py --id` 随时能捞回来；
- 每天最多搬 5 条（`daily_cap`），一次搬太多说明规则错了。

开关：`data/decay.json` 的 `enabled`（默认 **false**，要开才动）。
    python3 decay.py --dry     # 看会搬走哪些（默认）
    python3 decay.py --run     # 真搬（最多 daily_cap 条）
    python3 decay.py --stats   # 现在库里有多少条、多少条算寒暄
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "memory.db"
CFG = ROOT / "data" / "decay.json"

# 默认配置：第一版只开寒暄类，30 天，最多每天 5 条
DEFAULT = {"enabled": False, "days": 30, "max_importance": 2, "max_chars": 80,
           "daily_cap": 5, "kinds": ["event", "fact"]}

# 带这些字样的一律不动（托付、偏好、身份、健康、规矩）
PROTECTED = ("答应", "约定", "承诺", "生日", "规矩", "口令", "密码", "提醒", "别忘",
             "记得", "喜欢", "不喜欢", "爱吃", "过敏", "吃药", "医院", "手术",
             "名字", "叫", "项目", "工作", "交片", "合同", "钱", "工资", "妈", "爸",
             "老婆", "孩子", "猫", "狗", "书", "读到", "章")


def load_cfg() -> dict:
    try:
        d = json.loads(CFG.read_text("utf-8"))
    except Exception:
        d = {}
    out = dict(DEFAULT)
    out.update(d or {})
    return out


def save_cfg(d: dict) -> None:
    CFG.write_text(json.dumps(d, ensure_ascii=False, indent=1), "utf-8")


def candidates(cfg: dict | None = None) -> list[dict]:
    cfg = cfg or load_cfg()
    days = int(cfg.get("days") or 30)
    cut = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    kinds = tuple(cfg.get("kinds") or ["event", "fact"])
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    rows = c.execute(
        "SELECT id, created_at, kind, importance, text, source FROM memories "
        "WHERE merged_into IS NULL AND kind IN (%s) AND importance <= ? AND created_at <= ?"
        % ",".join("?" * len(kinds)),
        kinds + (int(cfg.get("max_importance") or 2), cut),
    ).fetchall()
    c.close()
    out = []
    for r in rows:
        t = str(r["text"] or "")
        if len(t) > int(cfg.get("max_chars") or 80):
            continue
        if any(w in t for w in PROTECTED):
            continue
        out.append(dict(r))
    return out


def run(dry: bool = True) -> list[dict]:
    """搬走（或只列出）寒暄类记忆。返回这次处理的条目。"""
    cfg = load_cfg()
    if not cfg.get("enabled") and not dry:
        print("淘汰没开（data/decay.json 的 enabled=false），什么都没动。")
        return []
    todo = candidates(cfg)[: int(cfg.get("daily_cap") or 5)]
    if not todo:
        print("没有该退场的寒暄记忆。")
        return []
    if dry:
        print("会退场 %d 条（dry-run，没动）：" % len(todo))
        for r in todo:
            print("  #%s %s ★%s %s" % (r["id"], r["created_at"][:10], r["importance"],
                                       str(r["text"])[:50].replace("\n", " ")))
        return todo
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    moved = []
    for r in todo:
        full = c.execute("SELECT * FROM memories WHERE id=?", (r["id"],)).fetchone()
        if not full:
            continue
        cols = [d[1] for d in c.execute("PRAGMA table_info(memories_archived)")]
        vals = {k: full[k] for k in full.keys() if k in cols and k not in ("archived_at", "archived_reason")}
        vals["archived_at"] = now
        vals["archived_reason"] = "decay:smalltalk:%dd" % int(load_cfg().get("days") or 30)
        keys = list(vals)
        c.execute("INSERT OR REPLACE INTO memories_archived(%s) VALUES(%s)"
                  % (",".join(keys), ",".join("?" * len(keys))), [vals[k] for k in keys])
        c.execute("DELETE FROM memories WHERE id=?", (r["id"],))
        moved.append(r)
    c.commit()
    c.close()
    print("退场 %d 条（搬进 memories_archived，可用 memory_restore 捞回）：" % len(moved))
    for r in moved:
        print("  #%s %s" % (r["id"], str(r["text"])[:50].replace("\n", " ")))
    return moved


def stats() -> None:
    cfg = load_cfg()
    c = sqlite3.connect(DB)
    total = c.execute("select count(*) from memories where merged_into is null").fetchone()[0]
    arch = c.execute("select count(*) from memories_archived").fetchone()[0]
    c.close()
    cand = candidates(cfg)
    print("主库 %d 条｜已归档 %d 条｜现在符合寒暄退场条件的 %d 条（上限每天 %d）"
          % (total, arch, len(cand), int(cfg.get("daily_cap") or 5)))
    print("开关：%s｜天数：%s｜最高重要度：%s"
          % ("开" if cfg.get("enabled") else "关", cfg.get("days"), cfg.get("max_importance")))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true", help="只看会搬走哪些（默认）")
    ap.add_argument("--run", action="store_true", help="真搬")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--enable", action="store_true", help="把 enabled 改成 true")
    ap.add_argument("--disable", action="store_true")
    a = ap.parse_args()
    if a.enable or a.disable:
        d = load_cfg()
        d["enabled"] = bool(a.enable)
        save_cfg(d)
        print("淘汰已%s" % ("打开" if a.enable else "关闭"))
        return 0
    if a.stats:
        stats()
        return 0
    run(dry=not a.run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
