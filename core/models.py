"""hua-seed（花种）统一模型出口（OpenAI-compatible）。

原则：
- 业务模块严禁写死模型名或 API 地址，统一从本模块读取；
- 默认兼容 DeepSeek / OpenAI / Ollama / vLLM 等所有 OpenAI Chat Completions 协议服务；
- 配置优先读取环境变量或根目录 `.env`：`LLM_API_KEY`、`LLM_BASE_URL`、`MODEL_FAST`、`MODEL_PRO`、`MODEL_CHAT`、`MODEL_VISION`。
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
    {"id": FAST, "label": "Fast", "note": "日常对话、轻活"},
    {"id": PRO, "label": "Pro", "note": "深度思考、兜底模型"},
]
MUST_LIST = (FAST, PRO)
ALL = tuple(dict.fromkeys((FAST, PRO, CHAT, VISION)))


def fallback_for(model: str) -> str:
    """服务端忙时自动切换到备选模型。"""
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
    """调用 OpenAI-compatible `/v1/chat/completions` 接口（纯标准库）。"""
    key = api_key()
    if not key:
        raise RuntimeError("缺少 LLM_API_KEY：请复制 .env.example 为 .env 并填入你的 API key。")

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
        raise RuntimeError(f"模型接口 HTTP {e.code}：{detail}") from e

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
