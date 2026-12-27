"""hua-seed unified notification adapter.

Decouples delivery from any proprietary chat client:
- Default `cli` mode: appends to `data/outbox.jsonl`;
- Optional `webhook` mode: validates URL via `core.netguard` and POSTs JSON;
- Extend here for Telegram, Discord, Slack, or custom channels.
"""
from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timedelta, timezone

from core import config, netguard

CST = timezone(timedelta(hours=8))
OUTBOX = config.ROOT / "data" / "outbox.jsonl"


def _record_outbox(channel: str, text: str, meta: dict | None = None) -> None:
    OUTBOX.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": datetime.now(CST).isoformat(timespec="seconds"),
        "channel": channel,
        "text": text,
    }
    if meta:
        entry["meta"] = meta
    with OUTBOX.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def send(text: str, *, channel: str = "proactive", meta: dict | None = None) -> tuple[bool, str]:
    """Deliver a notification and return `(ok, detail)`."""
    msg = (text or "").strip()
    if not msg:
        return False, "empty message"
    cfg = config.load_config().get("notifier") or {}
    mode = str(cfg.get("mode") or "cli").lower()

    if mode == "webhook":
        url = str(cfg.get("webhook_url") or "").strip()
        if not url:
            return False, "notifier.webhook_url is not configured"
        ok, why, _info = netguard.check_url(url)
        if not ok:
            return False, "webhook URL blocked by netguard: " + why
        payload = json.dumps({"channel": channel, "text": msg, "meta": meta or {}}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                _record_outbox(channel, msg, meta={"mode": "webhook", "status": resp.status})
                return True, f"webhook HTTP {resp.status}"
        except Exception as e:
            return False, f"webhook failed: {e}"

    _record_outbox(channel, msg, meta={"mode": "cli", **(meta or {})})
    return True, "written to outbox.jsonl"
