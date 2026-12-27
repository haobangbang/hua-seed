#!/usr/bin/env python3
"""Comprehensive sandbox unit tests for hua-seed engineering guardrails (fixed clocks, temp dirs)."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import ssl
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from companion import memory as M  # noqa: E402
from companion import memory_reconsolidate as MR  # noqa: E402
from companion import proactive as PA  # noqa: E402
from companion import statuscheck as SC  # noqa: E402
from companion import surf as S  # noqa: E402
from core import factcheck as FC  # noqa: E402
from core import memdb, memdomain, netguard, restrict, schedule_time, state_io  # noqa: E402
from core.tool_result import ToolResult  # noqa: E402

CST = timezone(timedelta(hours=8))


class TestUpgrades(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hua-upg-")).resolve()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_state_io_enable_wal_strict(self):
        db = self.tmp / "wal.db"
        c = state_io.connect_sqlite(db, timeout_ms=3000)
        try:
            mode = str(c.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            busy = int(c.execute("PRAGMA busy_timeout").fetchone()[0])
            self.assertEqual(mode, "wal")
            self.assertGreaterEqual(busy, 3000)
        finally:
            c.close()
        mem = sqlite3.connect(":memory:")
        try:
            state_io.enable_wal(mem, timeout_ms=2000, strict=True)
            mode = str(mem.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            self.assertEqual(mode, "memory")
        finally:
            mem.close()

    def test_memdb_backup_api_clears_and_preserves_schema(self):
        real = self.tmp / "real.db"
        sb = self.tmp / "sandbox.db"
        c = state_io.connect_sqlite(real)
        c.execute(
            "CREATE TABLE memories(id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, "
            "kind TEXT, importance INTEGER, source TEXT, domain TEXT, created_at TEXT, merged_into INTEGER)"
        )
        c.execute(
            "INSERT INTO memories(text, kind, importance, source, domain, created_at) "
            "VALUES ('secret note', 'note', 5, 'chat', 'relation', '2026-12-01T10:00:00+08:00')"
        )
        c.commit()
        c.close()

        old_real, old_sb, old_on, old_hs = memdb.REAL, memdb.SANDBOX, os.environ.get("XH_MEM_SANDBOX"), os.environ.get("HS_DB")
        memdb.REAL, memdb.SANDBOX = real, sb
        os.environ["XH_MEM_SANDBOX"] = "1"
        os.environ.pop("HS_DB", None)
        try:
            out = memdb.ensure()
            self.assertEqual(out, sb)
            self.assertTrue(sb.exists())
            sc = sqlite3.connect(sb)
            try:
                self.assertEqual(sc.execute("SELECT COUNT(*) FROM memories").fetchone()[0], 0)
            finally:
                sc.close()
            rc = sqlite3.connect(real)
            try:
                self.assertEqual(rc.execute("SELECT COUNT(*) FROM memories").fetchone()[0], 1)
            finally:
                rc.close()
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

    def test_restrict_strict_validation_deny_priority_and_apply_edit(self):
        cfg = self.tmp / "restrict.json"
        old_env, old_root = os.environ.get("HS_RESTRICT"), restrict.ROOT
        os.environ["HS_RESTRICT"] = str(cfg)
        restrict.ROOT = self.tmp
        try:
            cfg.write_text('{"mode":"normal","allow":"not-a-list"}', encoding="utf-8")
            self.assertEqual(restrict.load()["mode"], "restricted")

            cfg.write_text('{"mode":"normal","deny":["run_cmd"]}', encoding="utf-8")
            ok, why = restrict.decide("run_cmd", restrict.load())
            self.assertFalse(ok)
            self.assertIn("denylist", why)
            self.assertFalse(restrict.allows_tool("run_cmd"))
            self.assertIn("denylist", restrict.guard_call("run_cmd", {}))

            self.assertTrue(restrict._isolated_ok("data/books/a.txt", write=False))
            self.assertFalse(restrict._isolated_ok("data/books/a.txt", write=True))
            self.assertTrue(restrict._isolated_ok("data/notes/a.md", write=True))

            cfg.write_text('{"mode":"restricted","allow":["read_book"]}', encoding="utf-8")
            pending_dir = self.tmp / "data" / "pending"
            pending_dir.mkdir(parents=True, exist_ok=True)
            pid = "1227-120000-abcdef"
            (pending_dir / f"{pid}.json").write_text(
                json.dumps({"path": "data/notes/ok.md"}), encoding="utf-8"
            )
            bad = restrict.guard_call("apply_edit", {"pid": pid, "path": "data/notes/other.md"})
            self.assertIn("cannot override target path", bad)
        finally:
            restrict.ROOT = old_root
            if old_env is None:
                os.environ.pop("HS_RESTRICT", None)
            else:
                os.environ["HS_RESTRICT"] = old_env

    def test_netguard_egress_and_boundaries(self):
        old_policy, old_resolve = netguard.POLICY, netguard.resolve
        try:
            netguard.POLICY = {"egress_mode": "direct", "allow_fake_ip_range": True}
            netguard.resolve = lambda host, port=443: ["198.18.0.10"]
            self.assertFalse(netguard.check_url("https://example.com")[0])

            netguard.POLICY = {"egress_mode": "proxy", "allow_fake_ip_range": True}
            self.assertFalse(netguard.check_url("https://example.com")[0])

            netguard.POLICY = {
                "egress_mode": "proxy",
                "trusted_proxy": "http://127.0.0.1:7890",
                "allow_fake_ip_range": True,
            }
            ok, why, info = netguard.check_url("https://example.com")
            self.assertTrue(ok, why)
            self.assertTrue(info.get("fake_ip"))
            self.assertFalse(netguard.check_url("https://198.18.0.10")[0])

            netguard.POLICY = {"egress_mode": "direct"}
            netguard.resolve = lambda host, port=443: ["::ffff:127.0.0.1"]
            self.assertFalse(netguard.check_url("https://mapped.example")[0])

            netguard.resolve = lambda host, port=443: ["100.64.0.1"]  # allow-private-ip-test
            self.assertFalse(netguard.check_url("https://cgnat.example")[0])

            self.assertFalse(netguard.check_url("https://example.com:99999")[0])

            stripped = netguard._strip_sensitive_headers(
                {"Authorization": "secret-val", "Cookie": "a=b", "User-Agent": "ua"}
            )
            self.assertEqual(stripped, {"User-Agent": "ua"})
        finally:
            netguard.POLICY, netguard.resolve = old_policy, old_resolve

    def test_tool_result_contract(self):
        with self.assertRaises(ValueError):
            ToolResult(tool="remind", operation="add", outcome="maybe", display="x")
        tr = ToolResult(
            tool="remind",
            operation="add",
            outcome="ok",
            display="Added reminder #7",
            effect="scheduled",
            target_id=7,
            facts={"due": "2026-12-27T21:30:00+08:00"},
        )
        tf = tr.to_trace_fields()
        self.assertEqual(tf["status"], "ok")
        self.assertEqual(tf["effect"], "scheduled")
        self.assertEqual(tf["target_id"], 7)
        self.assertIn("due", tf["facts"])

    def test_schedule_time_pure_parser(self):
        now = datetime(2026, 12, 27, 10, 0, 0, tzinfo=CST)
        spec = schedule_time.parse_reminder("一个半小时后", "", now)
        self.assertIsInstance(spec, schedule_time.ScheduleSpec)
        self.assertEqual(spec.due_at, datetime(2026, 12, 27, 11, 30, 0, tzinfo=CST))

        spec2 = schedule_time.parse_reminder("+30m", "", now)
        self.assertEqual(spec2.due_at, datetime(2026, 12, 27, 10, 30, 0, tzinfo=CST))

        spec3 = schedule_time.parse_reminder("今晚9点半", "", now)
        self.assertEqual(spec3.due_at, datetime(2026, 12, 27, 21, 30, 0, tzinfo=CST))

        spec4 = schedule_time.parse_reminder("daily 08:30", "", now)
        self.assertEqual(spec4.rule, "daily:08:30")
        self.assertEqual(spec4.due_at, datetime(2026, 12, 28, 8, 30, 0, tzinfo=CST))

        spec5 = schedule_time.parse_reminder("每周五 18:00", "", now)
        self.assertEqual(spec5.rule, "weekly:5:18:00")
        self.assertEqual(spec5.due_at.isoweekday(), 5)

        spec6 = schedule_time.parse_reminder("1月2日 09:00", "", now)
        self.assertEqual(spec6.due_at, datetime(2027, 1, 2, 9, 0, 0, tzinfo=CST))

    def test_factcheck_tool_receipts_and_today_web_slips(self):
        cancelled_trace = [
            {"name": "remind", "status": "ok", "effect": "scheduled", "target_id": 5},
            {"name": "remind", "status": "ok", "effect": "cancelled", "target_id": 5},
        ]
        res6 = FC._factcheck("I've set a reminder for tonight at 9.", cancelled_trace)
        self.assertIn("Correction", res6)

        res8 = FC._factcheck(
            "Sorry, I can't send the sticker right now.",
            [{"name": "send_sticker", "status": "ok", "effect": "sent"}],
        )
        self.assertIn("send_sticker actually succeeded", res8)

        res9 = FC._factcheck(
            "I already read to chapter 30.",
            [{"name": "read_book", "status": "ok", "facts": {"to_chapter": 12}}],
        )
        self.assertIn("chapter 12", res9)

        kws = ["horizon", "trending"]
        self.assertTrue(FC._bad_today_web_time_claims("When I was browsing it the other day, it looked neat.", kws, used_web_this_turn=True))
        self.assertTrue(FC._bad_today_web_time_claims("Yesterday when I saw Horizon on Trending, it stood out.", kws))
        self.assertEqual(FC._bad_today_web_time_claims("You mentioned yesterday to check GitHub, so I read Horizon just now.", kws), [])
        self.assertEqual(FC._bad_today_web_time_claims("GitHub failed to load yesterday, but Horizon opened today.", kws), [])
        self.assertEqual(FC._bad_today_web_time_claims("A few days ago I read a textbook about compilers.", kws), [])

    def test_memdomain_query_relation_texts_and_legacy_db(self):
        db = self.tmp / "legacy.db"
        c = sqlite3.connect(db)
        c.execute("CREATE TABLE memories(id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT, source TEXT, created_at TEXT)")
        c.executemany(
            "INSERT INTO memories(text, source, created_at) VALUES (?, ?, ?)",
            [
                ("Check inbox tonight at 9", "chat", "2026-12-20T09:00:00+08:00"),
                ("commit failed code review", "chat", "2026-12-27T09:00:00+08:00"),
                ("Prefers warm water with no sugar", "chat", "2026-12-26T10:00:00+08:00"),
            ],
        )
        c.commit()
        c.close()
        out = memdomain.query_relation_texts(
            db,
            limit=5,
            include_date=True,
            skip_expired_relative_days=2,
            now_dt=datetime(2026, 12, 27, 12, 0, 0),
        )
        self.assertEqual(out, ["[2026-12-26] Prefers warm water with no sugar"])

    def test_memory_reconsolidate_dry_run_archive_restore_and_merge(self):
        db = self.tmp / "recon.db"
        old_db = M.DB
        M.DB = db
        try:
            c = M.connect()
            c.executemany(
                "INSERT INTO memories(text, kind, importance, source, domain, tags, layer, confidence, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    ("Saw a drifting autumn leaf outside the window", "fact", 1, "chat", "relation", "", "long", 1.0, "2026-10-01T10:00:00+08:00"),
                    ("Promise to organize the bookshelf this weekend", "fact", 1, "chat", "relation", "", "long", 1.0, "2026-10-01T10:00:00+08:00"),
                    ("Prefers reading technical docs in a quiet room", "preference", 3, "chat", "relation", "", "long", 1.0, "2026-11-01T10:00:00+08:00"),
                    ("Prefers reading technical docs in a quiet room daily", "preference", 3, "chat", "relation", "", "long", 1.0, "2026-11-20T10:00:00+08:00"),
                    ("Drinks hot americano coffee with no milk", "preference", 4, "chat", "relation", "", "core", 1.0, "2026-11-02T10:00:00+08:00"),
                    ("Drinks iced americano coffee with splash of milk", "preference", 4, "chat", "relation", "", "core", 1.0, "2026-11-22T10:00:00+08:00"),
                ],
            )
            c.execute(
                "INSERT INTO conflicts(created_at, a_id, b_id, similarity, status, note) "
                "VALUES ('2026-11-22', 5, 6, 0.72, 'open', 'preference_overlap')"
            )
            c.commit()
            c.close()

            now = datetime(2026, 12, 27, 12, 0, 0, tzinfo=CST)
            dry = MR.reconsolidate(db_path=db, now_dt=now, dry_run=True)
            self.assertEqual(len(dry["archived"]), 1)
            self.assertEqual(dry["archived"][0]["id"], 1)
            self.assertEqual(len(dry["merged"]), 1)

            check_c = sqlite3.connect(db)
            tables = {r[0] for r in check_c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            check_c.close()
            self.assertNotIn("memories_archived", tables)

            real = MR.reconsolidate(db_path=db, now_dt=now, dry_run=False)
            self.assertEqual(len(real["archived"]), 1)
            self.assertEqual(len(real["merged"]), 1)
            self.assertIn("span:2026-11-01~2026-11-20", real["merged"][0]["tags"])

            self.assertTrue(MR.restore_archived(1, db_path=db))
            rc = sqlite3.connect(db)
            self.assertIsNotNone(rc.execute("SELECT id FROM memories WHERE id=1").fetchone())
            rc.close()
        finally:
            M.DB = old_db

    def test_statuscheck_generic_bigrams_and_proactive_suppress(self):
        db = self.tmp / "status.db"
        old_db = M.DB
        M.DB = db
        try:
            M.remember("Limited-edition stamp reservation is cancelled for this year", kind="fact", importance=4)
            M.remember("Completed 2026-12-23 weekly summary archive", kind="fact", importance=3)

            self.assertTrue(SC.contradicted("Reminder tonight: limited-edition stamp reservation", db_path=db))
            self.assertEqual(SC.contradicted("Reminder: 2026-12-23 reading plan", db_path=db), "")
            self.assertEqual(SC.contradicted("The limited-edition stamp reservation was already cancelled, my bad", db_path=db), "")

            old_pa = (PA.ROOT, PA.THOUGHTS, PA.FILTERED, PA.STATE, PA.SENT, PA.notifier.send, PA.can_speak)
            PA.ROOT = self.tmp
            PA.THOUGHTS = self.tmp / "thoughts.jsonl"
            PA.FILTERED = self.tmp / "filtered.jsonl"
            PA.STATE = self.tmp / "p_state.json"
            PA.SENT = self.tmp / "p_sent.json"
            PA.can_speak = lambda: (True, "ok")
            sent = []
            PA.notifier.send = lambda text, **k: (sent.append(text) or (True, "ok"))
            try:
                now_s = datetime.now(CST).isoformat(timespec="seconds")
                PA.THOUGHTS.write_text(
                    json.dumps({"ts": now_s, "text": "Reminder tonight: limited-edition stamp reservation", "importance": 5}, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
                msg = PA.tick()
                self.assertEqual(sent, [])
                self.assertIn("no eligible thoughts", msg)
                self.assertIn("stale_claim", PA.FILTERED.read_text("utf-8"))
            finally:
                (PA.ROOT, PA.THOUGHTS, PA.FILTERED, PA.STATE, PA.SENT, PA.notifier.send, PA.can_speak) = old_pa
        finally:
            M.DB = old_db

    def test_surf_light_fetch_transient_retry(self):
        with mock.patch.object(
            netguard,
            "fetch",
            side_effect=[ssl.SSLError("EOF"), {"raw": b"ok-body", "charset": "utf-8"}],
        ) as m_fetch:
            txt = S._light_fetch_text("https://example.com", retries=1, retry_delay=0.0)
        self.assertEqual(txt, "ok-body")
        self.assertEqual(m_fetch.call_count, 2)

        with mock.patch.object(netguard, "fetch", side_effect=netguard.Blocked("blocked")) as m_blk:
            with self.assertRaises(netguard.Blocked):
                S._light_fetch_text("https://example.com", retries=2, retry_delay=0.0)
        self.assertEqual(m_blk.call_count, 1)

        http_err = urllib.error.HTTPError("https://example.com", 404, "Not Found", {}, None)
        with mock.patch.object(netguard, "fetch", side_effect=http_err) as m_http:
            with self.assertRaises(urllib.error.HTTPError):
                S._light_fetch_text("https://example.com", retries=2, retry_delay=0.0)
        self.assertEqual(m_http.call_count, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
