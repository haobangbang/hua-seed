#!/usr/bin/env python3
"""filepolicy.py —— 文件能不能被读，一处说了算（S3）。

为什么要有它（2026-10-29，外审）："策略必须在实际发送位置执行，不能只在一个入口加黑名单。"
现实是：工具侧有 `_private_path`、网页侧有 `_secret_path`，两套规则、两处维护，
**改了一处另一处就漏**（今天 `/api/file` 能读密钥、静态文件能穿越，都是这么来的）。

这里只做一件事：给一个路径 + 一个用途，回答"能不能读、为什么"。

用途（purpose）：
    model_tool  她要读文件（读进模型上下文）——**最严**：密钥和她的日记都挡
    web_ui      主人的看板在读——只挡**密钥**（日记他自己要能看）
    cmd         命令沙箱里的读写——挡密钥（真正的墙是 sandbox-exec，这里只做兜底）

分类（class）：
    secret  密钥/会话/备份/撤销快照
    diary   她的日记与私密自述
    other   其它

边界：路径不在项目里，判为 other 并放行——**越界由调用方自己的 resolve+parents 检查负责**，
这里不重复（重复写两套边界检查，迟早有一套是错的）。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SECRET_NAMES = ("config.json", "config.yaml", ".env", "identity.json", "session.json", "pending_action.json",
                "alerted.json", "auth.json", "voiceprint.json", "persona-backup.yaml")
SECRET_SUFFIXES = (".key", ".pem", ".p12")
SECRET_DIRS = ("data/backups", "data/undo")
DIARY_DIRS = ("data/diary", "data/self_private")

POLICY = {
    "model_tool": {"secret", "diary"},
    "web_ui": {"secret"},
    "cmd": {"secret"},
}


def classify(path) -> str:
    """secret / diary / other（不在项目里一律 other）。"""
    try:
        p = Path(path)
        rel = str(Path(path).resolve().relative_to(ROOT.resolve()))
    except Exception:
        return "other"
    if rel in SECRET_NAMES or Path(rel).name in SECRET_NAMES:
        return "secret"
    if p.suffix.lower() in SECRET_SUFFIXES:
        return "secret"
    # 2026-10-30 审计：startswith("data/backups") 会把 data/backups2 也拦了；按目录精确匹配
    def _under(dirname: str) -> bool:
        return rel == dirname or rel.startswith(dirname + "/")

    if any(_under(d) for d in SECRET_DIRS):
        return "secret"
    if any(_under(d) for d in DIARY_DIRS):
        return "diary"
    return "other"


def allowed(path, purpose: str = "model_tool") -> tuple:
    """(能不能读, 原因)。原因只在不能读时有内容。"""
    cls = classify(path)
    blocked = POLICY.get(purpose, POLICY["model_tool"])
    if cls in blocked:
        why = {"secret": "这是密钥/备份类文件", "diary": "这是她的日记/私密自述"}.get(cls, cls)
        return False, "%s，%s 用途下不给读" % (why, purpose)
    return True, ""


if __name__ == "__main__":
    import sys
    for a in (sys.argv[1:] or ["config.yaml", "docs/计划-总表.md"]):
        for purpose in ("model_tool", "web_ui"):
            ok, why = allowed(ROOT / a, purpose)
            print("%-40s %-11s %s" % (a, purpose, "可以" if ok else "拒：" + why))
