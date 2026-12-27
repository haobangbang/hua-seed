#!/usr/bin/env python3
"""filepolicy.py -- Single source of truth for file read access control.

Given a path and a purpose, answers whether reading is allowed and why.

Purposes:
    model_tool  Model reading files into context (strictest: blocks secrets & diary)
    web_ui      Owner dashboard viewing files (blocks secrets only)
    cmd         Sandboxed command access (blocks secrets as defense-in-depth)

Classes:
    secret      Keys, configs, sessions, backups, undo snapshots
    diary       Private journals and reflections
    other       Everything else (path traversal outside ROOT is enforced by callers)
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SECRET_NAMES = (
    "config.json", "config.yaml", ".env", "identity.json", "session.json",
    "pending_action.json", "alerted.json", "auth.json", "voiceprint.json", "persona-backup.yaml",
)
SECRET_SUFFIXES = (".key", ".pem", ".p12")
SECRET_DIRS = ("data/backups", "data/undo")
DIARY_DIRS = ("data/diary", "data/self_private")

POLICY = {
    "model_tool": {"secret", "diary"},
    "web_ui": {"secret"},
    "cmd": {"secret"},
}


def classify(path) -> str:
    """Return 'secret', 'diary', or 'other'."""
    try:
        p = Path(path)
        rel = str(Path(path).resolve().relative_to(ROOT.resolve()))
    except Exception:
        return "other"
    if rel in SECRET_NAMES or Path(rel).name in SECRET_NAMES:
        return "secret"
    if p.suffix.lower() in SECRET_SUFFIXES:
        return "secret"

    def _under(dirname: str) -> bool:
        return rel == dirname or rel.startswith(dirname + "/")

    if any(_under(d) for d in SECRET_DIRS):
        return "secret"
    if any(_under(d) for d in DIARY_DIRS):
        return "diary"
    return "other"


def allowed(path, purpose: str = "model_tool") -> tuple:
    """Return `(is_allowed, reason)`."""
    cls = classify(path)
    blocked = POLICY.get(purpose, POLICY["model_tool"])
    if cls in blocked:
        why = {"secret": "secret/backup file", "diary": "private diary file"}.get(cls, cls)
        return False, "%s is not readable under purpose=%s" % (why, purpose)
    return True, ""


if __name__ == "__main__":
    import sys
    for a in (sys.argv[1:] or ["config.yaml", "README.md"]):
        for purpose in ("model_tool", "web_ui"):
            ok, why = allowed(ROOT / a, purpose)
            print("%-40s %-11s %s" % (a, purpose, "ALLOW" if ok else "DENY: " + why))
