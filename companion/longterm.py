#!/usr/bin/env python3
"""hua-seed · Multi-day mission tracker stored in `data/missions.json`."""
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
F = ROOT / "data" / "missions.json"


def load():
    try:
        return json.loads(F.read_text("utf-8"))
    except Exception:
        return []


def save(items):
    F.parent.mkdir(exist_ok=True)
    F.write_text(json.dumps(items, ensure_ascii=False, indent=1), "utf-8")


def new(title, goal="", due=""):
    items = load()
    mid = max([m.get("id", 0) for m in items] or [0]) + 1
    items.append({
        "id": mid,
        "title": title.strip()[:60],
        "goal": goal.strip()[:200],
        "due": due.strip(),
        "status": "active",
        "progress": [],
        "created": time.strftime("%Y-%m-%d %H:%M"),
    })
    save(items)
    return mid


def log(mid, note):
    items = load()
    for m in items:
        if m["id"] == int(mid):
            m["progress"].append({"t": time.strftime("%m-%d %H:%M"), "note": note.strip()[:200]})
            m["updated"] = time.strftime("%Y-%m-%d %H:%M")
            save(items)
            return True
    return False


def close(mid):
    items = load()
    for m in items:
        if m["id"] == int(mid):
            m["status"] = "done"
            m["updated"] = time.strftime("%Y-%m-%d %H:%M")
            save(items)
            return True
    return False


def find_by_title(q: str):
    """Fuzzy-match an active mission by title."""
    q = (q or "").strip()
    if not q:
        return None
    cands = [m for m in load() if m.get("status") == "active"]
    for m in cands:
        if q in m["title"] or m["title"] in q:
            return m
    for m in cands:
        hit = sum(1 for ch in set(q) if ch in m["title"])
        if hit >= max(2, len(set(q)) // 2):
            return m
    return None


def listing() -> str:
    """List active missions first, then completed ones."""
    items = load()
    act = [m for m in items if m.get("status") != "done"]
    done = [m for m in items if m.get("status") == "done"]
    out = []
    if act:
        out.append("Active:")
        for m in act:
            last = m["progress"][-1]["note"] if m.get("progress") else "not started"
            out.append("  #%d %s | %s" % (m["id"], m["title"], last[:40]))
    if done:
        out.append("\nCompleted:")
        for m in done:
            out.append("  [done] %s" % m["title"])
    return "\n".join(out) or "(empty)"


def active():
    return [m for m in load() if m.get("status") == "active"]


def block(limit=3):
    ms = active()[:limit]
    if not ms:
        return ""
    out = ["\n\n[Active Multi-Day Missions]"]
    for m in ms:
        last = m["progress"][-1]["note"] if m.get("progress") else "not started"
        out.append(
            "- #%d %s | goal: %s | latest: %s%s"
            % (m["id"], m["title"], m.get("goal", "")[:40], last[:50], (" | due: " + m["due"]) if m.get("due") else "")
        )
    return "\n".join(out)


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "add":
        print(new(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else ""))
    elif len(sys.argv) > 1 and sys.argv[1] == "list":
        print(block() or "(no active missions)")
    else:
        print(json.dumps(load(), ensure_ascii=False, indent=1))
