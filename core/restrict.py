#!/usr/bin/env python3
"""Fail-closed permission gate: downward-only capability restriction.

Four modes (strictly downward-only):
    normal      Unrestricted (except explicit `deny` entries)
    read_only   Read/note only; blocks destructive or outbound tools
    restricted  Allowlist-only (`allow` + isolated `data/notes` & `data/books`)
    paused      Blocks all tools

Config lives in `data/restrict.json` (read fresh on every call).
Missing or malformed config always fails closed to `restricted` + `SAFE_ALLOW`.
"""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _cfg_path() -> Path:
    return Path(os.environ.get("HS_RESTRICT") or os.environ.get("XH_RESTRICT") or (ROOT / "data" / "restrict.json"))


DESTRUCTIVE = (
    "run_cmd", "run_python", "write_file", "delete_file", "apply_edit",
    "browse", "read_web", "watch_video", "video_frames", "look_image",
    "wechat_voice", "send_file",
)

MODES = ("normal", "read_only", "restricted", "paused")
SAFE_ALLOW = ("read_book", "search_memory", "remember", "board_list", "mission")


def load() -> dict:
    """Load `restrict.json`. Missing or invalid config fails closed to `restricted`."""
    p = _cfg_path()
    try:
        d = json.loads(p.read_text("utf-8"))
    except FileNotFoundError:
        return {
            "mode": "restricted", "allow": list(SAFE_ALLOW), "deny": [],
            "_note": "missing restrict.json; failing closed to restricted",
        }
    except Exception as e:  # noqa: BLE001
        return {
            "mode": "restricted", "allow": list(SAFE_ALLOW), "deny": [],
            "_note": "corrupt config: %s" % str(e)[:80],
        }
    if not isinstance(d, dict):
        return {
            "mode": "restricted", "allow": list(SAFE_ALLOW), "deny": [],
            "_note": "config root is not a JSON object",
        }

    def _invalid(reason):
        return {
            "mode": "restricted", "allow": list(SAFE_ALLOW), "deny": [],
            "_note": "invalid config (%s); failing closed to restricted" % reason,
        }

    raw_mode = d.get("mode")
    if not isinstance(raw_mode, str) or not raw_mode.strip():
        return _invalid("missing or empty mode")
    mode = raw_mode.strip().lower()
    if mode not in MODES:
        return _invalid("unknown mode %r" % raw_mode)
    for field in ("allow", "deny"):
        if field in d:
            vals = d.get(field)
            if not isinstance(vals, list) or any(not isinstance(x, str) for x in vals):
                return _invalid("%s must be a list of strings" % field)
    if "allow_do" in d:
        vals = d.get("allow_do")
        if not isinstance(vals, list) or any(not isinstance(x, str) for x in vals):
            return _invalid("allow_do must be a list of strings")
    d["mode"] = mode
    d["allow"] = list(d.get("allow") or [])
    d["deny"] = list(d.get("deny") or [])
    return d


_ALLOW_LABELS = {
    "read_book": "read_book", "search_memory": "search_memory", "recall": "recall",
    "remember": "remember", "board_list": "board_list", "mission": "mission",
    "self_schedule": "self_schedule", "remind": "remind", "find_surf": "find_surf",
    "send_sticker": "send_sticker", "look_image": "look_image", "video_frames": "video_frames",
    "run_cmd": "run_cmd (approval required)", "run_python": "run_python (approval required)",
    "confirm_action": "confirm_action", "board_update": "board_update", "goal": "goal",
    "mood": "mood", "capability": "capability", "toolbox": "toolbox", "profile_set": "profile_set",
}


def _allow_labels(cfg: dict) -> list:
    out = []
    for a in (cfg.get("allow") or []):
        if str(a) == "confirm_action":
            continue
        out.append(_ALLOW_LABELS.get(str(a), str(a)))
    return out or ["read_book"]


def decide(name: str, cfg: dict) -> tuple:
    """Pure decision logic. Returns `(allowed: bool, reason: str)`."""
    mode = cfg.get("mode", "normal")
    if mode == "paused":
        return False, "all tools are paused (mode=paused)"
    if name in cfg.get("deny", []):
        return False, "tool %s is explicitly denied in denylist" % name
    if mode == "normal":
        return True, ""
    if mode == "read_only":
        if name in DESTRUCTIVE:
            return False, "mode=read_only blocks destructive/outbound tool (%s)" % name
        return True, ""
    if mode == "restricted":
        if name in cfg.get("allow", []):
            return True, ""
        return False, (
            "mode=restricted allows only: %s. Tool %s is not permitted."
            % (", ".join(_allow_labels(cfg)), name)
        )
    return False, "unknown mode; failing closed"


_RESTRICTED_ARG_RULES = {
    "self_schedule": {"read"},
}

_ISOLATED_READ = {
    "read_file": ("data/notes/", "data/books/"),
    "list_dir": ("data/notes/", "data/books/"),
}

_ISOLATED_WRITE = ("propose_edit", "apply_edit")


def _rel(path: str) -> str:
    """Normalize an absolute path inside the repo to a repo-relative path."""
    p = str(path or "").strip()
    root = str(Path(__file__).resolve().parent.parent)
    if p.startswith(root):
        p = p[len(root):]
    return p.lstrip("/")


def _isolated_ok(rel: str, write: bool = False) -> bool:
    """Check whether `rel` resolves strictly inside isolated sandbox dirs (symlink & `..` safe).

    Write access is restricted to `data/notes`; read access allows `data/notes` and `data/books`.
    """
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
        if real == base or str(real).startswith(str(base) + os.sep):
            return True
    return False


def allows_tool(name: str) -> bool:
    """Return whether a tool may appear in the active tool menu under the current mode."""
    name = str(name or "")
    if name == "toolbox":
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
    """Validate both tool name and arguments. Returns empty string if allowed, else denial reason."""
    cfg = load()
    if str(name or "") in (cfg.get("deny") or []):
        return "[Restricted] tool %s is explicitly denied in denylist" % name
    if cfg.get("mode") == "normal":
        return ""
    if str(name or "") == "toolbox":
        return ""
    if name in _ISOLATED_READ and cfg.get("mode") in ("restricted", "read_only"):
        rel = _rel((args or {}).get("path") or "")
        if _isolated_ok(rel, write=False):
            return ""
    if name in _ISOLATED_WRITE and cfg.get("mode") == "restricted":
        _a = args or {}
        extra_path = _a.get("path") or ""
        _raw_path = extra_path
        if name == "apply_edit":
            _raw_path = ""
            if _a.get("pid"):
                import re as _re
                if not _re.fullmatch(r"\d{4}-\d{6}-[0-9a-f]{6,}", str(_a["pid"]).strip()):
                    return "[Restricted] invalid proposal id format: %s" % str(_a["pid"])[:40]
                try:
                    _f = ROOT / "data" / "pending" / ("%s.json" % str(_a["pid"])[:80])
                    _d = json.loads(_f.read_text("utf-8"))
                    _raw_path = str((_d or {}).get("path") or "")
                except Exception:
                    _raw_path = ""
            if extra_path and _raw_path and _rel(extra_path) != _rel(_raw_path):
                return "[Restricted] apply_edit cannot override target path; must match proposal path."
        rel = _rel(_raw_path)
        if _isolated_ok(rel, write=True):
            return ""
        if not _raw_path:
            if name == "apply_edit" and not str(_a.get("pid") or "").strip():
                return "[Restricted] apply_edit requires proposal id `pid`; nothing was written."
            return "[Restricted] proposal not found or unreadable target path: %s" % (
                str(_a.get("pid") or "(missing pid/path)")[:40]
            )
        return "[Restricted] writes are limited to data/notes; disallowed path: %s" % (rel or "(empty)")
    if name in _ISOLATED_READ and cfg.get("mode") in ("restricted", "read_only"):
        rel = _rel((args or {}).get("path") or "")
        return "[Restricted] reads are limited to data/notes and data/books; disallowed path: %s" % (rel or "(empty)")

    why = guard(name)
    if why:
        return why
    rule = _RESTRICTED_ARG_RULES.get(name)
    if rule:
        val = str((args or {}).get("do") or "").strip().lower()
        if val and val not in rule:
            return "[Restricted] only allowed action in restricted mode is %s (got %s)" % (", ".join(sorted(rule)), val)
    return ""


def cmd_needs_ok() -> bool:
    """Whether shell/code commands require explicit user confirmation (default True, fail-closed)."""
    try:
        v = load().get("cmd_needs_ok")
        return True if v is None else bool(v)
    except Exception:
        return True


def allow_do() -> set:
    """Autonomous actions permitted in restricted mode (`read` is always included)."""
    out = {"read"}
    try:
        v = load().get("allow_do")
        if isinstance(v, list):
            out |= {str(x).strip().lower() for x in v if str(x).strip()}
    except Exception:
        pass
    return out


def queued_allowed(do: str) -> str:
    """Re-verify permission when a queued autonomous task is due."""
    cfg = load()
    mode = cfg.get("mode", "normal")
    if mode == "normal":
        return ""
    if mode == "paused":
        return "[Restricted] mode=paused; queued task skipped"
    if str(do).strip().lower() in allow_do():
        return ""
    return "[Restricted] mode=%s only allows [%s]; task (%s) skipped" % (
        mode, ", ".join(sorted(allow_do())), do
    )


def guard(name: str) -> str:
    """Return a denial message string if blocked, or empty string if allowed."""
    ok, why = decide(name, load())
    if ok:
        return ""
    return "[Restricted] " + why


def status() -> dict:
    cfg = load()
    return {
        "mode": cfg.get("mode"),
        "allow": cfg.get("allow", []),
        "deny": cfg.get("deny", []),
        "note": cfg.get("_note", ""),
    }


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        print(repr(guard(sys.argv[1])))
    else:
        print(json.dumps(status(), ensure_ascii=False, indent=1))
