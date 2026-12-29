#!/usr/bin/env python3
"""Isolated sandbox unit tests for companion.wiki (bidirectional Markdown wiki)."""
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from companion import wiki as W  # noqa: E402

UTC8 = timezone(timedelta(hours=8))


class TestWiki(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hs-wiki-")).resolve()
        self.wiki_dir = self.tmp / "data" / "wiki"
        self.wiki_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_save_autolink_backlink_append_and_single_lock_suffix(self):
        r1 = W.save_page(
            "Local AI Guardrails",
            "Verification receipts prevent ungrounded tool claims in local AI companions.",
            tags=["AI", "Safety"],
            wiki_dir=self.wiki_dir,
            now_dt=datetime(2026, 12, 28, 9, 30, tzinfo=UTC8),
        )
        self.assertTrue(r1["ok"] and r1["created"])

        r2 = W.save_page(
            "Tool Receipt Design",
            "Structured receipts work well with Local AI Guardrails for claim verification.",
            tags=["AI"],
            wiki_dir=self.wiki_dir,
            now_dt=datetime(2026, 12, 28, 9, 45, tzinfo=UTC8),
        )
        self.assertTrue(r2["ok"])
        self.assertIn("Local AI Guardrails", r2["links"])
        self.assertIn("Local AI Guardrails", r2["backlinked"])

        # Lock file must not have a double `.lock.lock` suffix.
        self.assertTrue((self.wiki_dir / ".wiki.lock").exists())
        self.assertFalse((self.wiki_dir / ".wiki.lock.lock").exists())

        p1 = W.read_page("Local AI Guardrails", wiki_dir=self.wiki_dir)
        self.assertTrue(p1["ok"])
        self.assertIn("Tool Receipt Design", p1["links"])
        self.assertIn("Tool Receipt Design", p1["backlinks"])

        r3 = W.save_page(
            "Local AI Guardrails",
            "Append note: keep fail-closed defaults.",
            append=True,
            wiki_dir=self.wiki_dir,
            now_dt=datetime(2026, 12, 28, 10, 0, tzinfo=UTC8),
        )
        self.assertTrue(r3["ok"] and not r3["created"])
        p1_after = W.read_page("Local AI Guardrails", wiki_dir=self.wiki_dir)
        self.assertIn("Verification receipts", p1_after["body"])
        self.assertIn("fail-closed defaults", p1_after["body"])

    def test_path_traversal_search_and_persona_cue(self):
        W.save_page("../../etc/passwd", "sanitized safely", wiki_dir=self.wiki_dir)
        self.assertFalse((self.tmp / "etc").exists())

        W.save_page(
            "Horizon Radar",
            "Self-hosted AI news radar generating daily briefings.",
            tags=["GitHub", "Radar"],
            wiki_dir=self.wiki_dir,
        )
        hits = W.search_wiki(query="briefings", wiki_dir=self.wiki_dir)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["title"], "Horizon Radar")

        cue = W.persona_cue("Did we save Horizon Radar?", wiki_dir=self.wiki_dir)
        self.assertIn("[Related Wiki Pages]", cue)
        self.assertIn("Horizon Radar", cue)
        self.assertEqual(W.persona_cue("nice weather today", wiki_dir=self.wiki_dir), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
