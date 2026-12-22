#!/usr/bin/env python3
"""core 沙箱单测：state_io / memdb / restrict / memdomain / factcheck / netguard。

    XH_MEM_SANDBOX=1 python3 tests/test_core.py
"""
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import factcheck as FC  # noqa: E402
from core import memdb, memdomain, netguard, restrict, state_io  # noqa: E402

passed, failed = [], []


def check(label, cond, detail=""):
    (passed if cond else failed).append(label)
    print(("  ✅ " if cond else "  ❌ ") + label + (("   " + str(detail)[:140]) if not cond else ""))


tmp = Path(tempfile.mkdtemp(prefix="hua-core-")).resolve()
try:
    print("1) state_io：原子写 + 锁内更新 + WAL")
    p = tmp / "state.json"
    state_io.atomic_write_text(tmp / "a.txt", "hello")
    check("atomic_write_text", (tmp / "a.txt").read_text() == "hello")
    state_io.atomic_write_json(p, {"n": 1})
    check("atomic_write_json", state_io.load_json(p, {}) == {"n": 1})
    out = state_io.locked_update_json(p, lambda d: {"n": int(d["n"]) + 1}, {})
    check("locked_update_json", out == {"n": 2})
    db = tmp / "state.db"
    c = state_io.connect_sqlite(db)
    check("connect_sqlite WAL", str(c.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal")
    c.close()

    print("\n2) memdb：沙箱开关与路径")
    old_real, old_sb = memdb.REAL, memdb.SANDBOX
    old_hs = os.environ.get("HS_DB")
    memdb.REAL, memdb.SANDBOX = tmp / "real.db", tmp / "sb.db"
    old_on = os.environ.get("XH_MEM_SANDBOX")
    os.environ["XH_MEM_SANDBOX"] = "1"
    try:
        sb = memdb.install()
        check("on() 识别沙箱", memdb.on())
        check("install 返回沙箱库", sb == tmp / "sb.db" and sb.exists(), sb)
        check("HS_DB 指向沙箱", os.environ.get("HS_DB") == str(sb), os.environ.get("HS_DB"))
    finally:
        memdb.REAL, memdb.SANDBOX = old_real, old_sb
        if old_on is None:
            os.environ.pop("XH_MEM_SANDBOX", None)
        else:
            os.environ["XH_MEM_SANDBOX"] = old_on
        if old_hs is None:
            os.environ.pop("HS_DB", None)
        else:
            os.environ["HS_DB"] = old_hs

    print("\n3) restrict：坏配置收紧、四档、白名单与隔离路径")
    old_env = os.environ.get("HS_RESTRICT")
    cfg = tmp / "restrict.json"
    os.environ["HS_RESTRICT"] = str(cfg)
    try:
        check("缺配置按 restricted", restrict.load()["mode"] == "restricted")
        cfg.write_text('{"mode":"normal"}', "utf-8")
        check("normal 放行", restrict.decide("run_cmd", restrict.load())[0])
        cfg.write_text('{"mode":"paused"}', "utf-8")
        check("paused 全拒", not restrict.decide("search_memory", restrict.load())[0])
        cfg.write_text('{"mode":"restricted","allow":["find_surf","remind"]}', "utf-8")
        check("restricted 白名单", restrict.decide("find_surf", restrict.load())[0]
              and restrict.decide("remind", restrict.load())[0])
        check("restricted 非白名单拒", not restrict.decide("run_cmd", restrict.load())[0])
        check("隔离路径识别 data/notes", restrict._isolated_ok("data/notes/a.md"))
        check("路径穿模被拒", not restrict._isolated_ok("data/notes/../config.yaml"))
        cfg.write_text('{"mode":"read_only"}', "utf-8")
        check("read_only 拒破坏性、放只读", not restrict.decide("run_cmd", restrict.load())[0]
              and restrict.decide("find_surf", restrict.load())[0])
    finally:
        if old_env is None:
            os.environ.pop("HS_RESTRICT", None)
        else:
            os.environ["HS_RESTRICT"] = old_env

    print("\n4) memdomain：技术分享放行、运维串味拦截")
    check("放行技术分享", not memdomain.is_system("这个开源项目的 README 和部署脚本里用了 GPU 缓存、token、数据库接口"))
    check("拦截 commit 评审", memdomain.is_system("工程助手 commit 没过，代码评审意见要改"))
    check("system_hit 返回命中词", bool(memdomain.system_hit("data/compact 回填失败")))
    old_events = memdomain.EVENTS
    memdomain.EVENTS = tmp / "system_events.jsonl"
    try:
        memdomain.archive_system("工程助手 commit 失败", source="test")
        check("archive_system 写归档", "commit" in memdomain.EVENTS.read_text("utf-8"))
    finally:
        memdomain.EVENTS = old_events

    print("\n5) factcheck：真实链接放行、编造链接更正")
    good = FC._factcheck("看看这个 https://github.com/demo/project", [{"name": "find_surf", "result": "https://github.com/demo/project"}])
    check("查到的链接不误伤", "更正" not in good, good)
    bad = FC._factcheck("看看这个 https://github.com/fake/nope", [])
    check("编造 GitHub 链接补更正", "更正" in bad, bad)
    check("用户原话里的链接不误伤", "更正" not in FC._factcheck("你发的 github.com/demo/project", [], q="github.com/demo/project"))
    check("正常回答不动", FC._factcheck("今天天气不错。", []) == "今天天气不错。")

    print("\n6) netguard：私网拒绝、策略放行 fake-ip")
    old_policy, old_resolve = netguard.POLICY, netguard.resolve
    netguard.POLICY = {"allow_fake_ip_range": False}
    netguard.resolve = lambda host, port=443: ["93.184.216.34"]
    check("公网地址放行", netguard.check_url("https://example.com")[0])
    netguard.resolve = lambda host, port=443: ["10.0.0.1"]  # allow-private-ip-test
    ok, _why, _info = netguard.check_url("https://internal.example")
    check("私网地址被拒", not ok)
    netguard.resolve = lambda host, port=443: ["198.18.0.8"]
    netguard.POLICY = {"allow_fake_ip_range": True}
    ok, why, info = netguard.check_url("https://example.com")
    check("开启策略后 fake-ip 放行", ok and info.get("fake_ip") is True, why)
    netguard.resolve = lambda host, port=443: ["198.18.0.8", "127.0.0.1"]
    check("fake-ip 混入回环仍拒", not netguard.check_url("https://example.com")[0])
    netguard.POLICY, netguard.resolve = old_policy, old_resolve
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print()
print("通过 %d / 失败 %d" % (len(passed), len(failed)))
if failed:
    print("失败：", "、".join(failed))
    raise SystemExit(1)
print("core 沙箱验收通过。")
