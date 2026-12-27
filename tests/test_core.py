#!/usr/bin/env python3
"""Core sandbox tests: state_io / memdb / restrict / memdomain / factcheck / netguard.

    XH_MEM_SANDBOX=1 python3 tests/test_core.py
"""
import os
import shutil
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
    print(("  PASS " if cond else "  FAIL ") + label + (("   " + str(detail)[:140]) if not cond else ""))


tmp = Path(tempfile.mkdtemp(prefix="hua-core-")).resolve()
try:
    print("1) state_io: atomic writes + locked JSON update + verified WAL")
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

    print("\n2) memdb: sandbox toggle and DB routing")
    old_real, old_sb = memdb.REAL, memdb.SANDBOX
    old_hs = os.environ.get("HS_DB")
    memdb.REAL, memdb.SANDBOX = tmp / "real.db", tmp / "sb.db"
    old_on = os.environ.get("XH_MEM_SANDBOX")
    os.environ["XH_MEM_SANDBOX"] = "1"
    try:
        sb = memdb.install()
        check("on() detects sandbox", memdb.on())
        check("install returns sandbox DB", sb == tmp / "sb.db" and sb.exists(), sb)
        check("HS_DB points to sandbox", os.environ.get("HS_DB") == str(sb), os.environ.get("HS_DB"))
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

    print("\n3) restrict: fail-closed config, four modes, allowlist, isolated paths")
    old_env = os.environ.get("HS_RESTRICT")
    cfg = tmp / "restrict.json"
    os.environ["HS_RESTRICT"] = str(cfg)
    try:
        check("missing config fails closed to restricted", restrict.load()["mode"] == "restricted")
        cfg.write_text('{"mode":"normal"}', "utf-8")
        check("normal mode allows run_cmd", restrict.decide("run_cmd", restrict.load())[0])
        cfg.write_text('{"mode":"paused"}', "utf-8")
        check("paused mode denies all", not restrict.decide("search_memory", restrict.load())[0])
        cfg.write_text('{"mode":"restricted","allow":["find_surf","remind"]}', "utf-8")
        check("restricted allowlist permits listed tools", restrict.decide("find_surf", restrict.load())[0]
              and restrict.decide("remind", restrict.load())[0])
        check("restricted denies unlisted tools", not restrict.decide("run_cmd", restrict.load())[0])
        check("isolated path allows data/notes", restrict._isolated_ok("data/notes/a.md"))
        check("path traversal rejected", not restrict._isolated_ok("data/notes/../config.yaml"))
        cfg.write_text('{"mode":"read_only"}', "utf-8")
        check("read_only blocks destructive, allows read", not restrict.decide("run_cmd", restrict.load())[0]
              and restrict.decide("find_surf", restrict.load())[0])
    finally:
        if old_env is None:
            os.environ.pop("HS_RESTRICT", None)
        else:
            os.environ["HS_RESTRICT"] = old_env

    print("\n4) memdomain: allows tech sharing, isolates ops/code-review logs")
    check("allows general tech sharing", not memdomain.is_system("This open-source README uses GPU cache, tokens, and SQLite"))
    check("blocks commit / code review logs", memdomain.is_system("commit failed code review check"))
    check("system_hit returns matched token", bool(memdomain.system_hit("data/compact backfill failed")))
    old_events = memdomain.EVENTS
    memdomain.EVENTS = tmp / "system_events.jsonl"
    try:
        memdomain.archive_system("commit failed in CI", source="test")
        check("archive_system writes jsonl", "commit" in memdomain.EVENTS.read_text("utf-8"))
    finally:
        memdomain.EVENTS = old_events

    print("\n5) factcheck: verified links pass, fabricated links flagged")
    good = FC._factcheck("Check out https://github.com/demo/project", [{"name": "find_surf", "result": "https://github.com/demo/project"}])
    check("verified link passes", "Correction" not in good, good)
    bad = FC._factcheck("Check out https://github.com/fake/nope", [])
    check("fabricated GitHub link flagged", "Correction" in bad, bad)
    check("user-provided link passes", "Correction" not in FC._factcheck("About github.com/demo/project", [], q="github.com/demo/project"))
    check("plain reply untouched", FC._factcheck("Nice weather today.", []) == "Nice weather today.")

    print("\n6) netguard: blocks private IPs, honors fake-ip policy")
    old_policy, old_resolve = netguard.POLICY, netguard.resolve
    netguard.POLICY = {"allow_fake_ip_range": False}
    netguard.resolve = lambda host, port=443: ["93.184.216.34"]
    check("public IP allowed", netguard.check_url("https://example.com")[0])
    netguard.resolve = lambda host, port=443: ["10.0.0.1"]  # allow-private-ip-test
    ok, _why, _info = netguard.check_url("https://internal.example")
    check("private IP blocked", not ok)
    netguard.resolve = lambda host, port=443: ["198.18.0.8"]
    netguard.POLICY = {"allow_fake_ip_range": True}
    ok, why, info = netguard.check_url("https://example.com")
    check("fake-ip allowed when policy enabled", ok and info.get("fake_ip") is True, why)
    netguard.resolve = lambda host, port=443: ["198.18.0.8", "127.0.0.1"]
    check("fake-ip mixed with loopback still blocked", not netguard.check_url("https://example.com")[0])
    netguard.POLICY, netguard.resolve = old_policy, old_resolve
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print()
print("Passed %d / Failed %d" % (len(passed), len(failed)))
if failed:
    print("Failed:", ", ".join(failed))
    raise SystemExit(1)
print("Core sandbox suite PASSED.")
