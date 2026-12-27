#!/usr/bin/env python3
"""obs.py -- One action, one terminal observation record.

Design rules:
1. Terminal states are strictly `completed` / `skipped` / `failed` / `unknown`;
   retries increment `attempt_id` and deduplicate by `action_id`.
2. Separate `business_status` from `observation_status`.
3. Serialize multi-process writes via `fcntl.flock` on a stable lock file.
4. Logging failures never raise or re-run business logic; they write to `data/obs_failures.log`.
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
LOG = DATA / "obs.jsonl"
LOCK = DATA / "obs.lock"
FAIL = DATA / "obs_failures.log"
ROTATE_BYTES = 5 * 1024 * 1024
SCHEMA_VERSION = 1
POLICY_VERSION = os.environ.get("XH_POLICY", "2026-10-29.S2")
CST = timezone(timedelta(hours=8))

TERMINAL = ("completed", "skipped", "failed", "unknown")


def now_iso() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def new_action_id() -> str:
    return uuid.uuid4().hex[:12]


def _rotate_if_needed() -> None:
    """Rotate log file under the same lock to avoid racing writers."""
    try:
        if LOG.exists() and LOG.stat().st_size > ROTATE_BYTES:
            stamp = datetime.now(CST).strftime("%Y%m%d-%H%M%S")
            LOG.replace(DATA / ("obs-%s.jsonl" % stamp))
    except Exception:
        pass


def record(
    kind: str,
    *,
    action_id: str,
    trigger: str,
    origin: str = "",
    business_status: str,
    action: str = "",
    attempt_id: str = "1",
    parent_event_id: str = "",
    observation_status: str = "ok",
    source_ids=None,
    artifact_ids=None,
    extra=None,
    experiment_id: str = "",
) -> bool:
    """Write a terminal action observation. Returns True/False and never raises."""
    if os.environ.get("XH_NO_OBS") == "1":
        return True
    if business_status not in TERMINAL:
        extra = dict(extra or {})
        extra.setdefault("bad_status", str(business_status))
        business_status = "unknown"

    row = {
        "schema_version": SCHEMA_VERSION,
        "event_id": uuid.uuid4().hex[:12],
        "action_id": action_id or new_action_id(),
        "attempt_id": str(attempt_id),
        "parent_event_id": parent_event_id or "",
        "kind": kind,
        "trigger": trigger or "unknown",
        "origin": origin or "",
        "action": action,
        "business_status": business_status,
        "observation_status": observation_status or "ok",
        "source_ids": list(source_ids or []),
        "artifact_ids": list(artifact_ids or []),
        "policy_version": POLICY_VERSION,
        "experiment_id": experiment_id or os.environ.get("XH_EXP", ""),
        "ts": now_iso(),
    }
    if extra:
        row["extra"] = extra
    line = json.dumps(row, ensure_ascii=False)

    DATA.mkdir(parents=True, exist_ok=True)
    try:
        with open(LOCK, "a") as lk:
            try:
                import fcntl
                fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            except Exception:
                pass
            try:
                _rotate_if_needed()
                with LOG.open("a", encoding="utf-8") as f:
                    f.write(line + "\n")
                    f.flush()
                    os.fsync(f.fileno())
            finally:
                try:
                    import fcntl
                    fcntl.flock(lk.fileno(), fcntl.LOCK_UN)
                except Exception:
                    pass
        return True
    except Exception as e:  # noqa: BLE001
        try:
            with FAIL.open("a", encoding="utf-8") as f:
                f.write(
                    json.dumps({"ts": now_iso(), "error": str(e)[:120], "row": row}, ensure_ascii=False) + "\n"
                )
        except Exception:
            pass
        print("[obs] failed to write record: %s" % str(e)[:80], file=sys.stderr)
        return False


if __name__ == "__main__":
    ok = record(
        "action_result",
        action_id=new_action_id(),
        trigger="manual",
        origin="test",
        business_status="completed",
        action="selftest",
    )
    print("OK:" if ok else "FAIL:", LOG)
