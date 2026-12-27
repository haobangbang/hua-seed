"""hua-seed unified configuration loader.

- Pure Python standard library (PyYAML is an optional enhancement for YAML files);
- Centralizes names, paths, budgets, and network policies without hardcoding;
- Secrets are read from environment variables first, then root `.env`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent

DEFAULT_CONFIG: Dict[str, Any] = {
    "agent_name": "HuaSeed",
    "user_name": "User",
    "paths": {
        "data_dir": "data",
        "notes_dir": "data/notes",
        "books_dir": "data/books",
        "surf_dir": "data/surf",
        "journal_dir": "data/journal",
    },
    "proactive": {
        "quiet_hours": [23, 8],
        "day_max": 3,
        "min_gap_seconds": 10800,
        "max_age_seconds": 2700,
    },
    "budget": {
        "daily_token_limit": 500000,
    },
    "network": {
        "allow_fake_ip_range": False,
        "max_redirects": 3,
    },
    "notifier": {
        "mode": "cli",
        "webhook_url": "",
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _load_dotenv(path: Path) -> Dict[str, str]:
    """Minimal .env parser without external dependencies."""
    env: Dict[str, str] = {}
    if not path.exists():
        return env
    for raw in path.read_text("utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k:
            env[k] = v
    return env


def _load_yaml_file(path: Path) -> dict:
    """Load a YAML file if PyYAML is installed; otherwise return empty dict."""
    if not path.exists():
        return {}
    try:
        import yaml  # type: ignore
        data = yaml.safe_load(path.read_text("utf-8", errors="ignore"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _load_json_file(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text("utf-8", errors="ignore"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_config(root: Path | None = None) -> dict:
    """Load config.yaml (or config.json), falling back to DEFAULT_CONFIG."""
    base_dir = Path(root) if root else ROOT
    raw = _load_yaml_file(base_dir / "config.yaml")
    if not raw:
        raw = _load_json_file(base_dir / "config.json")
    return _deep_merge(DEFAULT_CONFIG, raw)


def get_env(key: str, default: str = "", root: Path | None = None) -> str:
    """Read process environment first, then root `.env`."""
    val = os.environ.get(key)
    if val is not None and str(val).strip() != "":
        return str(val).strip()
    base_dir = Path(root) if root else ROOT
    return _load_dotenv(base_dir / ".env").get(key, default).strip()


def agent_name() -> str:
    return str(load_config().get("agent_name") or "HuaSeed")


def user_name() -> str:
    return str(load_config().get("user_name") or "User")


def data_dir(root: Path | None = None) -> Path:
    base_dir = Path(root) if root else ROOT
    rel = str(load_config(base_dir).get("paths", {}).get("data_dir") or "data")
    return (base_dir / rel).resolve()


def notes_dir(root: Path | None = None) -> Path:
    base_dir = Path(root) if root else ROOT
    rel = str(load_config(base_dir).get("paths", {}).get("notes_dir") or "data/notes")
    return (base_dir / rel).resolve()


def books_dir(root: Path | None = None) -> Path:
    base_dir = Path(root) if root else ROOT
    rel = str(load_config(base_dir).get("paths", {}).get("books_dir") or "data/books")
    return (base_dir / rel).resolve()


def surf_dir(root: Path | None = None) -> Path:
    base_dir = Path(root) if root else ROOT
    rel = str(load_config(base_dir).get("paths", {}).get("surf_dir") or "data/surf")
    return (base_dir / rel).resolve()


def journal_dir(root: Path | None = None) -> Path:
    base_dir = Path(root) if root else ROOT
    rel = str(load_config(base_dir).get("paths", {}).get("journal_dir") or "data/journal")
    return (base_dir / rel).resolve()


def load_persona(root: Path | None = None) -> dict:
    """Load persona.yaml if present, falling back to persona.example.yaml."""
    base_dir = Path(root) if root else ROOT
    data = _load_yaml_file(base_dir / "persona.yaml")
    if data:
        return data
    return _load_yaml_file(base_dir / "persona.example.yaml")
