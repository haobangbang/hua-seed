#!/usr/bin/env python3
"""运行模式闸门：**只降能力，不放权**。

为什么有它（2026-10-29，外部审查第 02 号）：
计划原本写的回退是"审批改坏了就退回 loose"——那等于"修失败就把门重新打开"。
安全隐患不会因为我们的修复失败而消失。所以这里的模式只有三档，全是往下降的：

    normal      不限制（默认，等于现在的行为）
    read_only   只准读：命令/写文件/删东西/联网/看图/发语音 一律拒
    restricted  只准白名单里的工具（读书、查记忆、记笔记、看板…）
    paused      一个工具都不给

配置在 `data/restrict.json`（不存在 = normal）。改完立即生效，不用重启：
每次调用都会重新读这个文件——它很小，读一次不到 1ms。

设计上跟 `server.py:_tool()` 耦合：那是**模型调用工具的唯一入口**
（`_tool_inner` 只被它调用），所以一道闸就挡住了全部模型侧的工具调用。
HTTP 写端点不经过这里，另有 `require_master()`。
"""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _cfg_path() -> Path:
    return Path(os.environ.get("HS_RESTRICT") or os.environ.get("XH_RESTRICT") or (ROOT / "data" / "restrict.json"))


# 破坏性/对外动作：read_only 档一律拒
DESTRUCTIVE = (
    "run_cmd", "run_python", "write_file", "delete_file", "apply_edit",
    "browse", "read_web", "watch_video", "video_frames", "look_image",
    "wechat_voice", "send_file",
)

MODES = ("normal", "read_only", "restricted", "paused")

# 配置坏掉/模式不认识时能干什么：只留"读书 + 查记忆 + 记一笔 + 看板只读"
# 2026-10-29 外审：坏配置不能退回一个"其实还能读文件"的档（read_only 下 read_file 仍开）。
SAFE_ALLOW = ("read_book", "search_memory", "remember", "board_list", "mission")


def load() -> dict:
    """读配置。读不出来就当 read_only——坏掉的配置不能变成"全放行"。"""
    p = _cfg_path()
    try:
        d = json.loads(p.read_text("utf-8"))
    except FileNotFoundError:
        # 2026-10-30 审计：原来"没有配置文件 = normal"——rm 一下 restrict.json 就等于全放开。
        # 改成和"配置坏了"一样回 restricted（最严），要 normal 就显式写配置文件。
        return {"mode": "restricted", "allow": list(SAFE_ALLOW), "deny": [],
                "_note": "没有配置文件，按 restricted（最严）"}
    except Exception as e:  # noqa: BLE001
        return {"mode": "restricted", "allow": list(SAFE_ALLOW), "deny": [],
                "_note": "配置坏了：%s" % str(e)[:80]}
    if not isinstance(d, dict):
        return {"mode": "restricted", "allow": list(SAFE_ALLOW), "deny": [],
                "_note": "配置不是对象"}

    def _invalid(reason):
        return {"mode": "restricted", "allow": list(SAFE_ALLOW), "deny": [],
                "_note": "配置无效（%s），按 restricted 最严处理" % reason}

    raw_mode = d.get("mode")
    if not isinstance(raw_mode, str) or not raw_mode.strip():
        return _invalid("缺 mode 或 mode 为空")
    mode = raw_mode.strip().lower()
    if mode not in MODES:
        return _invalid("未知模式 %r" % raw_mode)
    for field in ("allow", "deny"):
        if field in d:
            vals = d.get(field)
            if not isinstance(vals, list) or any(not isinstance(x, str) for x in vals):
                return _invalid("%s 必须是字符串列表" % field)
    if "allow_do" in d:
        vals = d.get("allow_do")
        if not isinstance(vals, list) or any(not isinstance(x, str) for x in vals):
            return _invalid("allow_do 必须是字符串列表")
    d["mode"] = mode
    d["allow"] = list(d.get("allow") or [])
    d["deny"] = list(d.get("deny") or [])
    return d


_ALLOW_CN = {
    "read_book": "读书", "search_memory": "查记忆", "recall": "翻旧账", "remember": "记笔记",
    "board_list": "看板只读", "mission": "任务", "self_schedule": "给自己排读书",
    "remind": "定/查/改/取消定时提醒",
    "find_surf": "查冲浪笔记和链接",
    "send_sticker": "表情包", "look_image": "看图片", "video_frames": "看视频画面",
    "run_cmd": "跑命令（要先点头）", "run_python": "跑代码（要先点头）",
    "confirm_action": "执行点头过的动作", "board_update": "改看板", "goal": "记目标",
    "mood": "情绪", "capability": "看自己能力", "toolbox": "工具箱", "profile_set": "改画像",
}


def _allow_cn(cfg: dict) -> list:
    """把 allow 列表翻成人话（给拒绝话术用）。"""
    out = []
    for a in (cfg.get("allow") or []):
        if str(a) == "confirm_action":
            continue
        out.append(_ALLOW_CN.get(str(a), str(a)))
    return out or ["读书"]


def decide(name: str, cfg: dict) -> tuple:
    """纯逻辑，方便测。返回 (放行?, 理由)。"""
    mode = cfg.get("mode", "normal")
    if mode == "paused":
        return False, "现在所有工具都停着（mode=paused）"
    if name in cfg.get("deny", []):
        return False, "这个工具现在被停着（%s 在黑名单里）" % name
    if mode == "normal":
        return True, ""
    if mode == "read_only":
        if name in DESTRUCTIVE:
            return False, "现在只允许看和记，不许动手（%s）" % name
        return True, ""
    if mode == "restricted":
        if name in cfg.get("allow", []):
            return True, ""
        # 2026-11-07：以前这里写死"只允许读书/记忆/笔记/看板/排读书"——
        # 后来放开了表情包、看图、跑命令，这句还停在老版本，她照它告诉主人"只能读书、记忆、记笔记"。
        # 现在按 cfg 的 allow 现算，永远跟实际一致。
        return False, ("现在只允许：%s。这个（%s）暂时干不了——是模式收窄，不是你做错了"
                       % ("、".join(_allow_cn(cfg)), name))
    return False, "模式不认识，按最严处理"


# 2026-10-29（S1）：有些动作不是"工具名"能表达的，要按参数判
# 例：self_schedule 本身允许，但受限档只许排"读书"
_RESTRICTED_ARG_RULES = {
    "self_schedule": {"read"},      # do 只能是 read
}


# 收窄期间仍然允许"读她自己的东西"：只读、只在这个目录里
_ISOLATED_READ = {
    "read_file": ("data/notes/", "data/books/"),
    "list_dir": ("data/notes/", "data/books/"),
}

# 2026-10-30：她自己的地盘也要能**写**——不然"推进记录归她"是句空话
# （计划里的 note.write_isolated）。只写 data/notes/，其它路径照样要主人。
_ISOLATED_WRITE = ("propose_edit", "apply_edit")


def _rel(path: str) -> str:
    """把绝对路径折成项目内相对路径，方便判前缀。"""
    p = str(path or "").strip()
    root = str(Path(__file__).resolve().parent.parent)
    if p.startswith(root):
        p = p[len(root):]
    return p.lstrip("/")


def _isolated_ok(rel: str, write: bool = False) -> bool:
    """是不是允许隔离访问的目录（含归一化防穿模）；写只允许 data/notes。

    2026-10-29：第一版只做 startswith，`data/notes/../config.yaml` 直接放行了——
    **前缀匹配必须配合归一化**，否则多一个 .. 就穿出去。这里 resolve 之后比真实目录，
    顺带把软链接也管住。
    """
    import os as _os
    if not rel:
        return False
    root = Path(__file__).resolve().parent.parent
    try:
        real = (root / rel).resolve()
    except Exception:
        return False
    roots = ("data/notes",) if write else ("data/notes", "data/books")
    for pre in roots:
        base = (root / pre).resolve()
        if real == base or str(real).startswith(str(base) + _os.sep):
            return True
    return False


def allows_tool(name: str) -> bool:
    """这个模式下"这类工具"能不能用（不看路径）。给工具箱筛菜单用。

    2026-10-30：她调 toolbox 被模式拒，于是连"文件"这组都点不出来——
    但工具箱只是**看菜单**，不该按动作拦。菜单跟着能力走：能用的才列出来。
    """
    name = str(name or "")
    if name == "toolbox":          # 看菜单本身不做事，放行
        return True
    cfg = load()
    mode = cfg.get("mode") or "normal"
    if mode == "paused":
        return False
    if name in (cfg.get("deny") or []):
        return False
    if mode == "normal":
        return True
    allow = set(cfg.get("allow") or [])
    if name in SAFE_ALLOW or name in allow:
        return True
    if mode == "restricted" and (name in _ISOLATED_READ or name in _ISOLATED_WRITE):
        return True
    return False


def guard_call(name: str, args: dict) -> str:
    """在工具名之外，再按参数判一次（S1）。放行返回空串。"""
    cfg = load()
    if str(name or "") in (cfg.get("deny") or []):
        return "（运行模式限制）这个工具现在被停着（%s 在黑名单里）" % name
    if cfg.get("mode") == "normal":
        return ""
    # 看菜单不做事：toolbox 不该按动作拦（2026-10-30，她把"工具箱被拒"误读成"整坏了"）
    if str(name or "") == "toolbox":
        return ""
    # 只读自己目录：restricted / read_only 都放行，但**只限这两个前缀**
    if name in _ISOLATED_READ and cfg.get("mode") in ("restricted", "read_only"):
        rel = _rel((args or {}).get("path") or "")
        if _isolated_ok(rel, write=False):
            return ""
    if name in _ISOLATED_WRITE and cfg.get("mode") == "restricted":
        # apply_edit 的目标只能来自 pid 对应的提案；忽略/拒绝额外 path。
        _a = args or {}
        extra_path = _a.get("path") or ""
        _raw_path = extra_path
        if name == "apply_edit":
            _raw_path = ""
            if _a.get("pid"):
                import re as _re
                if not _re.fullmatch(r"\d{4}-\d{6}-[0-9a-f]{6,}", str(_a["pid"]).strip()):
                    return "（运行模式限制）编号格式不对：%s" % str(_a["pid"])[:40]
                try:
                    import json as _j
                    _f = ROOT / "data" / "pending" / ("%s.json" % str(_a["pid"])[:80])
                    _d = _j.loads(_f.read_text("utf-8"))
                    _raw_path = str((_d or {}).get("path") or "")
                except Exception:
                    _raw_path = ""
            if extra_path and _raw_path and _rel(extra_path) != _rel(_raw_path):
                return "（运行模式限制）apply_edit 不能改目标路径：以提案里记录的路径为准。"
        rel = _rel(_raw_path)
        if _isolated_ok(rel, write=True):
            return ""
        if not _raw_path:
            if name == "apply_edit" and not str(_a.get("pid") or "").strip():
                return ("（运行模式限制）apply_edit 缺少提案编号 pid（不能留空，请填入 propose_edit "
                        "返回的编号或提示词【当前待用户确认的文件改动】里的编号）。本次未写入。")
            return ("（运行模式限制）找不到这个提案，或者读不出它的目标文件：%s"
                    % (str(_a.get("pid") or "（pid 和 path 都没给）")[:40]))
        return ("（运行模式限制）现在只能改你自己的笔记目录（data/notes 下的文件），"
                "这个路径不行：%s" % (rel or "（没给路径）"))
    if name in _ISOLATED_READ and cfg.get("mode") in ("restricted", "read_only"):
        # 走到这里说明路径不在允许范围：说清是**路径**的问题，并给出能用的替代
        rel = _rel((args or {}).get("path") or "")
        return ("（只能读 data/notes 和 data/books 里的东西）这个路径不行：%s。"
                "要看别处的文件/桌面，用 run_cmd（每条命令都要主人先点头）。" % (rel or "（没给路径）"))

    why = guard(name)
    if why:
        return why
    rule = _RESTRICTED_ARG_RULES.get(name)
    if rule:
        val = str((args or {}).get("do") or "").strip().lower()
        if val and val not in rule:
            # 2026-11-06（P0.6②）：原来是给工程师看的"（运行模式限制）…do=read…"，
            # 她只能翻成"这功能只让我排读书"。换成一句她能直接用的话。
            return ("（这会儿只能排读书，%s 还排不了）" % val)
    return ""


def cmd_needs_ok() -> bool:
    """第三档（跑命令）的规矩：**每条**命令都要主人说「可以」才执行。

    2026-11-07 主人定："开到能用就收" + 计划原话"每次都要你点头"。
    默认 True；`restrict.json` 里写 `cmd_needs_ok: false` 才放开（不推荐）。
    读不出来一律按 True（fail-closed）。
    """
    try:
        v = load().get("cmd_needs_ok")
        return True if v is None else bool(v)
    except Exception:
        return True


def allow_do() -> set:
    """收窄期间**她自己能做的事**（read / surf …）。按档开，写在 restrict.json 的 `allow_do`。

    2026-11-06：S8 收尾，第一档放开 `surf`。以前这里写死"只有读书"，
    开一档就得改代码；现在改成配置，开下一档只动 json。
    `read` 永远在，不用配。
    """
    out = {"read"}
    try:
        v = load().get("allow_do")
        if isinstance(v, list):
            out |= {str(x).strip().lower() for x in v if str(x).strip()}
    except Exception:
        pass
    return out


def queued_allowed(do: str) -> str:
    """到点执行"她自己排的任务"时再查一次（S1）。

    2026-10-29：闸门原来只盖模型调工具的入口；排队里的任务到点照样跑，
    等于绕过限制。这里给队列一个自己的检查点。
    """
    cfg = load()
    mode = cfg.get("mode", "normal")
    if mode == "normal":
        return ""
    if mode == "paused":
        return "（运行模式限制）现在全部暂停，约的事不执行"
    if str(do).strip().lower() in allow_do():
        return ""
    return "（运行模式限制）现在是 %s，只能执行「%s」，这条（%s）不执行" % (
        mode, "、".join(sorted(allow_do())), do)


def guard(name: str) -> str:
    """被拒时返回一句人话（给模型/人看），放行返回空串。"""
    ok, why = decide(name, load())
    if ok:
        return ""
    return "（运行模式限制）" + why


def status() -> dict:
    cfg = load()
    return {"mode": cfg.get("mode"), "allow": cfg.get("allow", []),
            "deny": cfg.get("deny", []), "note": cfg.get("_note", "")}


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        print(repr(guard(sys.argv[1])))
    else:
        print(json.dumps(status(), ensure_ascii=False, indent=1))
