"""hua-seed 统一通知通道适配器。

彻底解耦具体即时通讯插件：
- 默认 `cli` 模式：打印到控制台并追加写入 `data/outbox.jsonl`；
- 可选 `webhook` 模式：经 `core.netguard` 安全校验后 POST JSON 到自定义地址；
- 使用者可在此接入 Telegram / 飞书 / 微信 / Discord 等自定义适配器。
"""
from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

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
    """投递一条消息，返回 `(ok, detail)`。"""
    msg = (text or "").strip()
    if not msg:
        return False, "消息为空"
    cfg = config.load_config().get("notifier") or {}
    mode = str(cfg.get("mode") or "cli").lower()

    if mode == "webhook":
        url = str(cfg.get("webhook_url") or "").strip()
        if not url:
            return False, "未配置 notifier.webhook_url"
        ok, why, _info = netguard.check_url(url)
        if not ok:
            return False, "webhook 地址被安全策略拦截：" + why
        payload = json.dumps({"channel": channel, "text": msg, "meta": meta or {}}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                _record_outbox(channel, msg, meta={"mode": "webhook", "status": resp.status})
                return True, f"webhook HTTP {resp.status}"
        except Exception as e:
            return False, f"webhook 发送失败：{e}"

    _record_outbox(channel, msg, meta={"mode": "cli", **(meta or {})})
    return True, "已写入 outbox.jsonl"
