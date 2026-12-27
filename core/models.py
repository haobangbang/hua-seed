"""hua-seed unified OpenAI-compatible LLM gateway.

Principles:
- Business modules never hardcode model names or API endpoints;
- Works with DeepSeek, OpenAI, Ollama, vLLM, and any OpenAI Chat Completions endpoint;
- Configured via env vars or root `.env`:
  `LLM_API_KEY`, `LLM_BASE_URL`, `MODEL_FAST`, `MODEL_PRO`, `MODEL_CHAT`, `MODEL_VISION`.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from core import config, usagelog


def host() -> str:
    return config.get_env("LLM_BASE_URL", "https://api.deepseek.com").rstrip("/")


def api_key() -> str:
    return config.get_env("LLM_API_KEY") or config.get_env("DEEPSEEK_API_KEY") or config.get_env("OPENAI_API_KEY")


def _model_env(key: str, default: str) -> str:
    return config.get_env(key, default)


HOST = host()
FAST = _model_env("MODEL_FAST", "deepseek-flash")
PRO = _model_env("MODEL_PRO", "deepseek-v4-pro")
CHAT = _model_env("MODEL_CHAT", "deepseek-chat")
VISION = _model_env("MODEL_VISION", CHAT)
DEFAULT = FAST

MODEL_CHOICES = [
    {"id": FAST, "label": "Fast", "note": "Daily chat and lightweight tasks"},
    {"id": PRO, "label": "Pro", "note": "Deep reasoning and fallback model"},
]
MUST_LIST = (FAST, PRO)
ALL = tuple(dict.fromkeys((FAST, PRO, CHAT, VISION)))


def fallback_for(model: str) -> str:
    """Return the fallback model when the primary endpoint is busy."""
    return PRO if str(model).startswith(FAST) else FAST


def chat(
    messages: List[Dict[str, Any]],
    *,
    model: Optional[str] = None,
    tools: Optional[List[Dict[str, Any]]] = None,
    temperature: float = 0.7,
    max_tokens: int = 1200,
    timeout: int = 60,
    source: str = "chat",
) -> Dict[str, Any]:
    """Call an OpenAI-compatible `/v1/chat/completions` endpoint using stdlib only."""
    key = api_key()
    if not key:
        raise RuntimeError("Missing LLM_API_KEY: copy .env.example to .env and configure your API key.")

    use_model = model or DEFAULT
    base = host()
    endpoint = base if base.endswith("/chat/completions") else (
        base + "/chat/completions" if base.endswith("/v1") else base + "/v1/chat/completions"
    )
    body: Dict[str, Any] = {
        "model": use_model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if tools:
        body["tools"] = tools

    req = urllib.request.Request(
        endpoint,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="ignore")[:300]
        raise RuntimeError(f"LLM API HTTP {e.code}: {detail}") from e

    usage = data.get("usage") or {}
    try:
        usagelog.record(
            source=source,
            model=use_model,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
        )
    except Exception:
        pass
    return data
