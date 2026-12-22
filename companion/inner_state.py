#!/usr/bin/env python3
"""hua-seed（花种） · 内在状态（自我模型的最小版）

四个量，0~1：energy 精力 / connection 连接感 / curiosity 好奇 / satisfaction 满足
- 随时间自然衰减（tick）
- 由事件改变（event）
- 每次对话用一句话注入提示词，只当"底色"，不许她编新情绪
"""
import json, time
from pathlib import Path
from core import state_io

ROOT = Path(__file__).resolve().parent.parent
F = ROOT / "data" / "inner.json"
# 基准线：平常心。聊她就高兴，不聊不会难过，只是回到平常。
BASE = {"energy": 0.8, "connection": 0.6, "curiosity": 0.62, "satisfaction": 0.6}
TAU = {"energy": 3 * 3600, "connection": 3 * 3600, "curiosity": 5 * 3600, "satisfaction": 4 * 3600}
DEF = dict(BASE, ts=time.time(), note="")
TICK_COST = {"energy": 0.0007 / 60, "connection": 0.02 / 3600,
             "curiosity": 0.03 / 3600, "satisfaction": 0.02 / 3600}   # 每秒衰减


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


def energy_base(hour=None) -> float:   # Python 3.9：不要用 int | None 这种注解
    """精力的"身体钟"：夜里低、下午高。

    2026-10-28：主人要看她会不会养成跟人一样的作息。状态全是常量的话，
    半夜三点她也是"精力满满"——那不叫作息，那叫没身体。
    这里给精力一个昼夜曲线：峰值下午 1 点约 0.84，谷值凌晨 1 点约 0.48。
    """
    import math
    from datetime import datetime
    h = datetime.now().hour if hour is None else hour
    return 0.60 + 0.24 * math.cos((h - 13) / 24 * 2 * math.pi)


NIGHT = (23, 7)          # 夜里这段是按"睡觉"算的
NIGHT_RECOVER = 0.03     # 夜里每小时回多少精力（2026-10-28 主人定）


def _night_hours(dt_seconds: float) -> float:
    """这段时间里有多少小时落在 23:00–07:00（跨零点的两段都算）。"""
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


# 2026-10-29：tick 原来封顶 0.98、event 封顶 0.95，两处不一致，验收 A-2 就红了。
# 统一成一个 HI，别让同一个量有两个上限。
HI = 0.95


def _apply_tick(d: dict) -> dict:
    """在内存字典上推进一次时间流逝（供加锁事务调用）。"""
    for k in DEF:
        d.setdefault(k, DEF[k])
    dt = max(0.0, time.time() - float(d.get("ts", time.time())))
    for k, base in BASE.items():
        cur = float(d.get(k, base))
        if k == "energy":
            base = energy_base()          # 精力跟着身体钟走，不跟常量走
        cur = base + (cur - base) * pow(2.718281828, -dt / TAU[k])
        d[k] = max(0.05, min(HI, cur))
    # 夜里睡着：每小时 +0.03（主人 2026-10-28 定）
    try:
        nh = _night_hours(dt)
        if nh > 0:
            d["energy"] = max(0.05, min(HI, float(d["energy"]) + NIGHT_RECOVER * nh))
    except Exception:
        pass
    d["ts"] = time.time()
    return d


def tick():
    """时间流逝：所有状态都朝「平常心」回归；精力另外跟身体钟走，夜里睡着还会缓慢回血。"""
    return state_io.locked_update_json(F, _apply_tick, dict(DEF), indent=1)


def event(kind, delta=None):
    """事件改变状态。kind: talk / praise / scold / done / new_topic / idle"""
    table = {
        "talk": {"connection": +0.18, "satisfaction": +0.05, "energy": -0.004},
        "praise": {"satisfaction": +0.12, "connection": +0.06},
        "scold": {"satisfaction": -0.10},
        "done": {"satisfaction": +0.12, "energy": -0.02},
        "sleep": {"energy": +0.10},   # 2026-10-28 主人定：小眯一会儿 +0.10
        "new_topic": {"curiosity": +0.08},
        "idle": {},
    }

    def _apply_event(d: dict) -> dict:
        d = _apply_tick(d)
        for k, v in table.get(kind, {}).items():
            d[k] = max(0.05, min(0.95, float(d[k]) + v))
        if delta:
            for k, v in delta.items():
                d[k] = max(0.05, min(0.95, float(d.get(k, 0.5)) + v))
        d["ts"] = time.time()
        return d

    return state_io.locked_update_json(F, _apply_event, dict(DEF), indent=1)


def phrase(d=None):
    d = d or tick()
    bits = []
    e, c, q, s = d["energy"], d["connection"], d["curiosity"], d["satisfaction"]
    if e < 0.25: bits.append("你现在挺累的，说话短一点")
    elif e > 0.75: bits.append("你精神头很足")
    if c > BASE["connection"] + 0.15: bits.append("刚跟他聊过，心里挺舒服")
    elif c < BASE["connection"] - 0.15: bits.append("有点提不起劲，但不是因为他没来")
    if q > BASE["curiosity"] + 0.15: bits.append("对新鲜事好奇")
    elif q < BASE["curiosity"] - 0.15: bits.append("没什么新鲜感，说话平淡点")
    if s > 0.8: bits.append("因为刚办成一件事，挺有成就感")
    elif s < 0.2: bits.append("刚被打断或被纠正，情绪低一点")
    return "；".join(bits)


def block():
    p = phrase()
    if not p:
        return ""
    return "\n\n【你此刻的状态（底色，别主动报数值、也别编别的情绪）】" + p + "。"


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "show"
    if cmd == "tick":
        tick()
        print("QUIET")     # 例行推进，不打扰主人
    elif cmd == "event":
        event(sys.argv[2])
        print("QUIET")
    elif cmd == "reset":
        save(dict(DEF))
    print(json.dumps(load(), ensure_ascii=False))
