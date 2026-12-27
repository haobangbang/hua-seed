#!/usr/bin/env python3
"""hua-seed · Minimal internal state model (energy / connection / curiosity / satisfaction).

Four bounded floats in [0.05, 0.95]:
- Naturally decay toward circadian/baseline equilibria (`tick`);
- Shift smoothly on interaction events (`event`);
- Injected as a subtle tone hint into prompts without exposing raw numbers.
"""
import json
import time
from pathlib import Path
from core import state_io

ROOT = Path(__file__).resolve().parent.parent
F = ROOT / "data" / "inner.json"
BASE = {"energy": 0.8, "connection": 0.6, "curiosity": 0.62, "satisfaction": 0.6}
TAU = {"energy": 3 * 3600, "connection": 3 * 3600, "curiosity": 5 * 3600, "satisfaction": 4 * 3600}
DEF = dict(BASE, ts=time.time(), note="")
TICK_COST = {
    "energy": 0.0007 / 60, "connection": 0.02 / 3600,
    "curiosity": 0.03 / 3600, "satisfaction": 0.02 / 3600,
}


def load():
    try:
        d = json.loads(F.read_text("utf-8"))
        for k in DEF:
            d.setdefault(k, DEF[k])
        return d
    except Exception:
        return dict(DEF)


def save(d):
    d["ts"] = time.time()
    state_io.atomic_write_json(F, d, indent=1)


def energy_base(hour=None) -> float:
    """Circadian baseline for energy: peaks around 13:00 (~0.84), troughs around 01:00 (~0.48)."""
    import math
    from datetime import datetime
    h = datetime.now().hour if hour is None else hour
    return 0.60 + 0.24 * math.cos((h - 13) / 24 * 2 * math.pi)


NIGHT = (23, 7)
NIGHT_RECOVER = 0.03
HI = 0.95


def _night_hours(dt_seconds: float) -> float:
    """Count hours elapsed within the 23:00-07:00 overnight recovery window."""
    from datetime import datetime, timedelta
    now = datetime.now()
    start = now - timedelta(seconds=dt_seconds)
    h = 0.0
    cur = start
    step = timedelta(minutes=10)
    while cur < now:
        nxt = min(cur + step, now)
        hrs = (nxt - cur).total_seconds() / 3600.0
        if cur.hour >= NIGHT[0] or cur.hour < NIGHT[1]:
            h += hrs
        cur = nxt
    return h


def _apply_tick(d: dict) -> dict:
    for k in DEF:
        d.setdefault(k, DEF[k])
    dt = max(0.0, time.time() - float(d.get("ts", time.time())))
    for k, base in BASE.items():
        cur = float(d.get(k, base))
        if k == "energy":
            base = energy_base()
        cur = base + (cur - base) * pow(2.718281828, -dt / TAU[k])
        d[k] = max(0.05, min(HI, cur))
    try:
        nh = _night_hours(dt)
        if nh > 0:
            d["energy"] = max(0.05, min(HI, float(d["energy"]) + NIGHT_RECOVER * nh))
    except Exception:
        pass
    d["ts"] = time.time()
    return d


def tick():
    """Advance internal state toward baseline under a cross-process file lock."""
    return state_io.locked_update_json(F, _apply_tick, dict(DEF), indent=1)


def event(kind, delta=None):
    """Apply an interaction event (`talk` / `praise` / `scold` / `done` / `sleep` / `new_topic` / `idle`)."""
    table = {
        "talk": {"connection": +0.18, "satisfaction": +0.05, "energy": -0.004},
        "praise": {"satisfaction": +0.12, "connection": +0.06},
        "scold": {"satisfaction": -0.10},
        "done": {"satisfaction": +0.12, "energy": -0.02},
        "sleep": {"energy": +0.10},
        "new_topic": {"curiosity": +0.08},
        "idle": {},
    }

    def _apply_event(d: dict) -> dict:
        d = _apply_tick(d)
        for k, v in table.get(kind, {}).items():
            d[k] = max(0.05, min(HI, float(d[k]) + v))
        if delta:
            for k, v in delta.items():
                d[k] = max(0.05, min(HI, float(d.get(k, 0.5)) + v))
        d["ts"] = time.time()
        return d

    return state_io.locked_update_json(F, _apply_event, dict(DEF), indent=1)


def phrase(d=None):
    d = d or tick()
    bits = []
    e, c, q, s = d["energy"], d["connection"], d["curiosity"], d["satisfaction"]
    if e < 0.25:
        bits.append("feeling low on energy, keep replies brief")
    elif e > 0.75:
        bits.append("feeling energetic")
    if c > BASE["connection"] + 0.15:
        bits.append("feeling warmly connected after chatting")
    elif c < BASE["connection"] - 0.15:
        bits.append("quiet and low-key")
    if q > BASE["curiosity"] + 0.15:
        bits.append("curious about new ideas")
    elif q < BASE["curiosity"] - 0.15:
        bits.append("matter-of-fact tone")
    if s > 0.8:
        bits.append("satisfied after finishing something")
    elif s < 0.2:
        bits.append("subdued after a correction")
    return "; ".join(bits)


def block():
    p = phrase()
    if not p:
        return ""
    return "\n\n[Current Mood Baseline (do not report numeric values): " + p + ".]"


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "show"
    if cmd == "tick":
        tick()
        print("QUIET")
    elif cmd == "event":
        event(sys.argv[2])
        print("QUIET")
    elif cmd == "reset":
        save(dict(DEF))
    print(json.dumps(load(), ensure_ascii=False))
