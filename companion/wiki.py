#!/usr/bin/env python3
"""hua-seed · Bidirectional Personal Knowledge Base (Obsidian-compatible Markdown + [[wikilinks]]).

Stores notes, reading reflections, and project research as `data/wiki/<title>.md`:
- Automatically discovers related existing pages by keyword 2-grams and shared tags;
- Automatically maintains bidirectional backlinks (when A links to B, `[[A]]` is added to B idempotently);
- Pure Python 3.9+ standard library, cross-process file lock (`.wiki.lock`), atomic writes, and path-traversal guards.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from core import config, state_io

DEFAULT_TZ = timezone(timedelta(hours=8))

_LINK_RE = re.compile(r"\[\[([^\[\]|#\n]+?)(?:\|[^\[\]\n]+)?\]\]")
_RELATED_SEC_RE = re.compile(r"\n*##\s*(?:Related Pages|关联页面)\s*\n([\s\S]*)$", re.I)
_ZH_SEG_RE = re.compile(r"[\u4e00-\u9fff]+")
_EN_TOK_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{2,}")
_BAD_TITLE_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

_STOP_WORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "about", "wiki",
    "note", "notes", "page", "pages", "related", "idea", "ideas", "question",
    "关于", "一个", "这个", "那个", "什么", "怎么", "可以", "不是", "就是", "没有",
    "自己", "觉得", "感觉", "一些", "因为", "所以", "但是", "如果", "今天", "昨天",
    "关联", "页面", "笔记", "知识", "整理", "内容", "记录", "想法", "问题",
})


def _now_dt() -> datetime:
    return datetime.now(DEFAULT_TZ)


def default_wiki_dir() -> Path:
    return config.data_dir() / "wiki"


def _dir(wiki_dir: Optional[Path] = None) -> Path:
    return Path(wiki_dir) if wiki_dir is not None else default_wiki_dir()


def sanitize_title(title: str) -> str:
    """Sanitize a page title into a safe filename stem, preventing path traversal."""
    s = " ".join(str(title or "").strip().split())
    s = s.replace("..", "")
    s = _BAD_TITLE_CHARS_RE.sub("", s).strip(" .")
    return s[:60]


def _page_path(title: str, wiki_dir: Optional[Path] = None) -> Optional[Path]:
    clean = sanitize_title(title)
    if not clean:
        return None
    base = _dir(wiki_dir).resolve()
    target = (base / (clean + ".md")).resolve()
    if target.parent != base:
        return None
    return target


def _extract_tokens(text: str) -> Set[str]:
    s = str(text or "")
    out: Set[str] = set()
    for seg in _ZH_SEG_RE.findall(s):
        if len(seg) >= 2:
            for i in range(len(seg) - 1):
                g = seg[i:i + 2]
                if g not in _STOP_WORDS:
                    out.add(g)
    for tok in _EN_TOK_RE.findall(s):
        low = tok.lower()
        if low not in _STOP_WORDS:
            out.add(low)
    return out


def _normalize_tags(raw_tags: Any) -> List[str]:
    if not raw_tags:
        return []
    if isinstance(raw_tags, str):
        parts = re.split(r"[,，\s#]+", raw_tags)
    elif isinstance(raw_tags, (list, tuple, set)):
        parts = [str(x) for x in raw_tags]
    else:
        return []
    out: List[str] = []
    for p in parts:
        t = sanitize_title(p).replace(" ", "-")
        if t and t not in out:
            out.append(t[:24])
    return out[:10]


def _normalize_links(raw_links: Any, self_title: str = "") -> List[str]:
    if not raw_links:
        return []
    if isinstance(raw_links, str):
        parts = re.split(r"[,，;；\n]+", raw_links)
    elif isinstance(raw_links, (list, tuple, set)):
        parts = [str(x) for x in raw_links]
    else:
        return []
    out: List[str] = []
    for p in parts:
        t = sanitize_title(str(p).strip("[] "))
        if t and t != self_title and t not in out:
            out.append(t)
    return out[:12]


def parse_page(raw: str, fallback_title: str = "") -> Dict[str, Any]:
    """Parse a Markdown wiki page's YAML frontmatter, body, and `[[links]]`."""
    text = str(raw or "")
    meta: Dict[str, Any] = {
        "title": fallback_title,
        "tags": [],
        "created": "",
        "updated": "",
    }
    body = text
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            fm = text[4:end]
            body = text[end + 5:].lstrip("\n")
            for line in fm.splitlines():
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                k = k.strip().lower()
                v = v.strip()
                if k == "title" and v:
                    meta["title"] = v.strip('"\'')
                elif k == "tags":
                    inner = v.strip("[] ")
                    meta["tags"] = _normalize_tags(inner.split(",") if inner else [])
                elif k in ("created", "updated"):
                    meta[k] = v.strip('"\'')

    links: List[str] = []
    m = _RELATED_SEC_RE.search(body)
    main_body = body
    if m:
        main_body = body[:m.start()].rstrip()
        for lm in _LINK_RE.finditer(m.group(1)):
            lt = sanitize_title(lm.group(1))
            if lt and lt != meta["title"] and lt not in links:
                links.append(lt)
    for lm in _LINK_RE.finditer(main_body):
        lt = sanitize_title(lm.group(1))
        if lt and lt != meta["title"] and lt not in links:
            links.append(lt)

    return {
        "title": meta["title"] or fallback_title,
        "tags": meta["tags"],
        "created": meta["created"],
        "updated": meta["updated"],
        "body": main_body.strip(),
        "links": links,
    }


def render_page(
    title: str,
    body: str,
    tags: List[str],
    links: List[str],
    created: str,
    updated: str,
) -> str:
    tag_str = ", ".join(tags)
    lines = [
        "---",
        f"title: {title}",
        f"tags: [{tag_str}]",
        f"created: {created}",
        f"updated: {updated}",
        "---",
        "",
        (body or "").strip(),
    ]
    clean_links = [lk for lk in links if lk and lk != title]
    if clean_links:
        lines.extend(["", "## Related Pages"])
        for lk in clean_links:
            lines.append(f"- [[{lk}]]")
    return "\n".join(lines).rstrip() + "\n"


def _load_all_pages(wiki_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    base = _dir(wiki_dir)
    if not base.exists():
        return []
    pages: List[Dict[str, Any]] = []
    for p in sorted(base.glob("*.md")):
        try:
            parsed = parse_page(p.read_text("utf-8", errors="ignore"), fallback_title=p.stem)
            parsed["path"] = p
            pages.append(parsed)
        except Exception:
            continue
    return pages


def _find_related_titles(
    title: str,
    body: str,
    tags: List[str],
    existing_pages: List[Dict[str, Any]],
    limit: int = 5,
) -> List[str]:
    """Discover related pages using title mentions, shared tags, and token overlap."""
    toks = _extract_tokens(title + " " + body)
    tag_set = set(tags)
    scored: List[Tuple[float, str]] = []
    for pg in existing_pages:
        other_title = pg["title"]
        if other_title == title:
            continue
        score = 0.0
        if other_title.lower() in (title + " " + body).lower():
            score += 6.0
        if title.lower() in (pg["title"] + " " + pg["body"]).lower():
            score += 4.0
        shared_tags = tag_set & set(pg.get("tags") or [])
        if shared_tags:
            score += 3.0 * len(shared_tags)
        other_toks = _extract_tokens(pg["title"] + " " + pg["body"][:800])
        overlap = len(toks & other_toks)
        if overlap >= 2:
            score += min(6.0, overlap * 1.2)
        if score >= 3.0:
            scored.append((score, other_title))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [t for _s, t in scored[:limit]]


def _ensure_backlink(
    target_title: str,
    source_title: str,
    now_str: str,
    wiki_dir: Optional[Path] = None,
) -> bool:
    """Idempotently add `[[source_title]]` to an existing target page."""
    p = _page_path(target_title, wiki_dir)
    if p is None or not p.exists() or target_title == source_title:
        return False
    parsed = parse_page(p.read_text("utf-8", errors="ignore"), fallback_title=target_title)
    if source_title in parsed["links"]:
        return False
    new_links = list(parsed["links"]) + [source_title]
    rendered = render_page(
        title=parsed["title"],
        body=parsed["body"],
        tags=parsed["tags"],
        links=new_links,
        created=parsed["created"] or now_str[:10],
        updated=parsed["updated"] or now_str,
    )
    state_io.atomic_write_text(p, rendered)
    return True


def save_page(
    title: str,
    content: str,
    tags: Any = None,
    links: Any = None,
    append: bool = False,
    wiki_dir: Optional[Path] = None,
    now_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Create or update a wiki page, auto-linking related pages and maintaining backlinks."""
    clean_title = sanitize_title(title)
    if not clean_title:
        return {"ok": False, "error": "Title cannot be empty or contain only invalid characters."}
    clean_body = str(content or "").strip()
    if not clean_body:
        return {"ok": False, "error": "Note content cannot be empty."}
    p = _page_path(clean_title, wiki_dir)
    if p is None:
        return {"ok": False, "error": "Path traversal rejected."}

    now = now_dt or _now_dt()
    now_str = now.strftime("%Y-%m-%d %H:%M")
    day_str = now.strftime("%Y-%m-%d")
    base = _dir(wiki_dir)
    base.mkdir(parents=True, exist_ok=True)
    # Pass stem without `.lock` because state_io.file_lock appends `.lock`.
    lock_file = base / ".wiki"

    with state_io.file_lock(lock_file):
        existing = _load_all_pages(base)
        existed = p.exists()
        prev = parse_page(p.read_text("utf-8", errors="ignore"), fallback_title=clean_title) if existed else None

        in_tags = _normalize_tags(tags)
        if append and prev:
            merged_tags = list(dict.fromkeys(prev["tags"] + in_tags))
        else:
            merged_tags = in_tags or (prev["tags"] if prev else [])
        if append and prev and prev["body"]:
            final_body = prev["body"] + f"\n\n### {now_str}\n" + clean_body
        else:
            final_body = clean_body

        explicit_links = _normalize_links(links, self_title=clean_title)
        inline_links = _normalize_links(_LINK_RE.findall(final_body), self_title=clean_title)
        auto_links = _find_related_titles(clean_title, final_body, merged_tags, existing)
        prev_links = prev["links"] if (append and prev) else []

        all_links: List[str] = []
        for lk in prev_links + explicit_links + inline_links + auto_links:
            if lk and lk != clean_title and lk not in all_links:
                all_links.append(lk)

        created_str = prev["created"] if (prev and prev["created"]) else day_str
        rendered = render_page(
            title=clean_title,
            body=final_body,
            tags=merged_tags,
            links=all_links,
            created=created_str,
            updated=now_str,
        )
        state_io.atomic_write_text(p, rendered)

        backlinked: List[str] = []
        for lk in all_links:
            if _ensure_backlink(lk, clean_title, now_str, wiki_dir=base):
                backlinked.append(lk)

    try:
        rel_path = str(p.resolve().relative_to(config.root().resolve()))
    except Exception:
        rel_path = str(p)

    return {
        "ok": True,
        "title": clean_title,
        "path": rel_path,
        "created": not existed,
        "tags": merged_tags,
        "links": all_links,
        "auto_linked": [x for x in auto_links if x not in explicit_links],
        "backlinked": backlinked,
    }


def read_page(title: str, wiki_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Read a wiki page by exact or substring title match, including backlinks."""
    clean = sanitize_title(title)
    if not clean:
        return {"ok": False, "error": "Missing page title."}
    base = _dir(wiki_dir)
    pages = _load_all_pages(base)
    target = None
    for pg in pages:
        if pg["title"].lower() == clean.lower():
            target = pg
            break
    if target is None:
        for pg in pages:
            if clean.lower() in pg["title"].lower() or pg["title"].lower() in clean.lower():
                target = pg
                break
    if target is None:
        return {"ok": False, "error": f"Wiki page not found: {clean}"}

    backlinks = [
        pg["title"] for pg in pages
        if pg["title"] != target["title"] and target["title"] in pg.get("links", [])
    ]
    return {
        "ok": True,
        "title": target["title"],
        "tags": target["tags"],
        "created": target["created"],
        "updated": target["updated"],
        "body": target["body"],
        "links": target["links"],
        "backlinks": backlinks,
    }


def search_wiki(
    query: str = "",
    tag: str = "",
    limit: int = 6,
    wiki_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Search wiki pages by keyword and/or tag."""
    q = str(query or "").strip().lower()
    want_tag = sanitize_title(tag).lower() if tag else ""
    pages = _load_all_pages(wiki_dir)
    if not pages:
        return []
    q_toks = _extract_tokens(q)
    scored: List[Tuple[float, Dict[str, Any]]] = []
    for pg in pages:
        pg_tags_low = [t.lower() for t in pg.get("tags", [])]
        if want_tag and want_tag not in pg_tags_low:
            continue
        score = 0.0
        if not q:
            score = 1.0
        else:
            if q in pg["title"].lower():
                score += 6.0
            if any(q in t for t in pg_tags_low):
                score += 4.0
            if q in pg["body"].lower():
                score += 3.0
            if q_toks:
                overlap = len(q_toks & _extract_tokens(pg["title"] + " " + pg["body"]))
                score += overlap * 1.2
        if score > 0:
            scored.append((score, pg))
    scored.sort(key=lambda x: (-x[0], -len(x[1].get("links", [])), x[1].get("title", "")))
    out = []
    for _s, pg in scored[:max(1, min(20, int(limit or 6)))]:
        out.append({
            "title": pg["title"],
            "tags": pg["tags"],
            "updated": pg["updated"],
            "links": pg["links"],
            "snippet": " ".join(pg["body"].split())[:160],
        })
    return out


def list_pages(limit: int = 20, wiki_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    pages = _load_all_pages(wiki_dir)
    pages.sort(key=lambda x: (x.get("updated") or x.get("created") or "", x["title"]), reverse=True)
    return [
        {
            "title": pg["title"],
            "tags": pg["tags"],
            "updated": pg["updated"],
            "links": pg["links"],
        }
        for pg in pages[:max(1, min(50, int(limit or 20)))]
    ]


def persona_cue(q: str, limit: int = 2, wiki_dir: Optional[Path] = None) -> str:
    """Return a concise prompt cue when user input mentions an existing wiki title or tag."""
    text = str(q or "").strip()
    if len(text) < 2:
        return ""
    low = text.lower()
    pages = _load_all_pages(wiki_dir)
    if not pages:
        return ""
    hits: List[Dict[str, Any]] = []
    for pg in pages:
        t = pg["title"]
        if len(t) >= 2 and t.lower() in low:
            hits.append(pg)
            continue
        if any(len(tg) >= 2 and tg.lower() in low for tg in pg.get("tags", [])):
            hits.append(pg)
    if not hits:
        return ""
    parts = []
    for pg in hits[:limit]:
        lk_s = (" | links: " + ", ".join(f"[[{x}]]" for x in pg["links"][:3])) if pg.get("links") else ""
        parts.append(f"{pg['title']} ({pg.get('updated') or 'existing'}{lk_s})")
    return "\n[Related Wiki Pages] " + "; ".join(parts)
