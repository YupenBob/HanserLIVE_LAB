#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for the update agent's building blocks (no network)."""
import importlib
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE / "tools"))
import monthly_update as mu  # noqa: E402
import mp3_archive as m3  # noqa: E402
import mp4_archive as m4  # noqa: E402
import build_transcript_db as btd  # noqa: E402


class SiteUpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "output").mkdir()
        (self.tmp / "data").mkdir()
        (self.tmp / "tools").mkdir()
        self.archive = self.tmp / "output/archive.json"
        stub = mu.make_stub_row("2026-12-18", "【直播回放】测试 2026年12月18日20点场",
                                "https://www.bilibili.com/video/BV1test000001", 120)
        self.archive.write_text(json.dumps(
            {"rows": [stub], "stream_count": 1, "generated_at": "2026-12-19T00:00:00"},
            ensure_ascii=False), encoding="utf-8")
        self.patches = [
            mock.patch.object(mu, "ARCHIVE", str(self.archive)),
            mock.patch.object(mu, "DATA", str(self.tmp / "data")),
            mock.patch.object(mu, "TOOLS", str(self.tmp / "tools")),
            mock.patch.object(mu, "offline_match", lambda *a, **k: None),
        ]
        self.api = mock.patch.object(mu, "api", side_effect=self._fake_api)
        for p in self.patches:
            p.start()
        self.api.start()

    def tearDown(self):
        self.api.stop()
        for p in self.patches:
            p.stop()

    def _fake_api(self, path, params, tries=4, timeout=25):
        ds = params.get("date", "")
        if path == "/lives/getdate":
            return {"code": 0, "list": ["18"] if ds.startswith("2026-12") else []}
        if path == "/lives/getinfo":
            return {"code": 0, "list": [{"title": "测试标题", "start_time": "2026-12-18 20:00:00",
                                         "end_time": "2026-12-18 22:00:00"}]}
        if path == "/lives/getbydate":
            return {"code": 0, "list": [{"time": "20:10", "name": "歌", "author": "hanser"}]}
        if path == "/livecontents/getbydate":
            return {"code": 0, "list": [{"content": "0:00 开场聊天，内容已经补充完整了哦，这句转录足够长，可以算作人工转录内容。"}]}
        return {"code": 0, "list": []}

    def test_stub_replaced_by_site_row_keeps_bili_link(self):
        res = mu.run_update(apply=True, months=1, refresh_dates=[], rebuild=False)
        self.assertIn("2026-12-18", res["new"])
        rows = json.load(open(self.archive, encoding="utf-8"))["rows"]
        row = rows[0]
        self.assertNotIn("stub", row)
        self.assertEqual(row["title"], "测试标题")
        self.assertEqual(row["bili_url"], "https://www.bilibili.com/video/BV1test000001")
        self.assertTrue(row["has_link"])
        self.assertGreater(row["transcript_chars"], 10)

    def test_transcript_refresh_updates_only_when_content_changes(self):
        # first turn the stub into a real row via update
        mu.run_update(apply=True, months=1, refresh_dates=[], rebuild=False)
        # now the site adds transcript content to an existing row
        def api2(path, params, tries=4, timeout=25):
            if path == "/livecontents/getbydate":
                return {"code": 0, "list": [{"content": "0:00 后补的人工转录内容，确实有内容了。"}]}
            if path == "/lives/getbydate":
                return {"code": 0, "list": []}
            if path == "/lives/getinfo":
                return {"code": 0, "list": [{"title": "测试标题", "start_time": "2026-12-18 20:00:00",
                                             "end_time": "2026-12-18 22:00:00"}]}
            return {"code": 0, "list": ["18"] if params.get("date", "").startswith("2026-12") else []}
        with mock.patch.object(mu, "api", side_effect=api2):
            res = mu.run_update(apply=True, months=1, refresh_dates=["2026-12-18"], rebuild=False)
        self.assertEqual(res["refreshed"], ["2026-12-18"])
        rows = json.load(open(self.archive, encoding="utf-8"))["rows"]
        self.assertIn("后补的人工转录", rows[0]["content"])
        # second refresh with same content = no change
        with mock.patch.object(mu, "api", side_effect=api2):
            res2 = mu.run_update(apply=True, months=1, refresh_dates=["2026-12-18"], rebuild=False)
        self.assertFalse(res2["changed"])


class JobTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.p3 = mock.patch.object(m3, "DB_PATH", self.tmp / "mp3.db")
        self.p3.start()
        c = sqlite3.connect(self.tmp / "mp3.db")
        c.execute("CREATE TABLE IF NOT EXISTS jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT UNIQUE,"
                  " source TEXT, title TEXT, parts TEXT, songs TEXT, transcript TEXT,"
                  " partial INTEGER DEFAULT 0, status TEXT DEFAULT 'pending', node TEXT,"
                  " lease REAL DEFAULT 0, attempts INTEGER DEFAULT 0, error TEXT, mp3_size INTEGER,"
                  " segments INTEGER, remote_key TEXT, updated REAL)")
        c.commit()
        c.close()

    def tearDown(self):
        self.p3.stop()

    def test_ensure_job_is_idempotent(self):
        a = m3.ensure_job("2026-12-18", "t", "official", [{"bvid": "BV1", "page": 1}])
        b = m3.ensure_job("2026-12-18", "other", "official", [])
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(b["title"], "t")
        c = sqlite3.connect(self.tmp / "mp3.db")
        self.assertEqual(c.execute("SELECT count(*) FROM jobs").fetchone()[0], 1)


class TranscriptDbTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "output/asr").mkdir(parents=True)
        (self.tmp / "data/mp3").mkdir(parents=True)
        self.archive = self.tmp / "output/archive.json"
        self.asr = self.tmp / "output/asr/2026-12-18.lrc"
        self.asr.write_text("[00:00] 你好呀，这是 ASR 的第一句话。\n[00:05] 第二句话也在这里。\n",
                            encoding="utf-8")
        self.archive.write_text(json.dumps({"rows": [{
            "date": "2026-12-18", "title": "测试", "source": "official", "content": "0:00 人工记录内容",
            "transcript_chars": 7, "has_transcript": True, "duration_min": 10}]},
            ensure_ascii=False), encoding="utf-8")
        c = sqlite3.connect(self.tmp / "data/mp3/jobs.db")
        c.execute("CREATE TABLE jobs (date TEXT, source TEXT, title TEXT, status TEXT)")
        c.execute("INSERT INTO jobs VALUES('2026-12-18','official','测试','verified')")
        c.commit()
        c.close()
        self.patches = [
            mock.patch.object(btd, "BASE", self.tmp),
            mock.patch.object(btd, "ARCH", self.archive),
            mock.patch.object(btd, "ASR_DIR", self.tmp / "output/asr"),
            mock.patch.object(btd, "DB", self.tmp / "data/transcript_db.sqlite"),
            mock.patch.object(btd, "EXPORT", self.tmp / "data/transcript_db.jsonl.gz"),
            mock.patch.object(btd, "EXPORT_DIR", self.tmp / "data/transcript_db"),
            mock.patch.object(btd, "MANIFEST", self.tmp / "data/transcript_db/manifest.json"),
            mock.patch.object(btd, "STATS", self.tmp / "data/transcript_db_stats.json"),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_incremental_and_per_date_export(self):
        btd.main(["--dates", "2026-12-18"])
        man = json.load(open(self.tmp / "data/transcript_db/manifest.json"))
        self.assertIn("2026-12-18", man["dates"])
        self.assertTrue((self.tmp / "data/transcript_db/2026-12-18.jsonl.gz").exists())
        c = sqlite3.connect(self.tmp / "data/transcript_db.sqlite")
        self.assertEqual(c.execute("SELECT count(*) FROM docs").fetchone()[0], 1)
        self.assertEqual(c.execute("SELECT count(*) FROM asr").fetchone()[0], 2)
        # change archive content and rebuild incrementally: old rows must be replaced
        rows = json.load(open(self.archive))["rows"]
        rows[0]["content"] = "0:00 后补的人工转录，比较长的一句话。"
        rows[0]["transcript_chars"] = 30
        json.dump({"rows": rows}, open(self.archive, "w"), ensure_ascii=False)
        btd.main(["--dates", "2026-12-18"])
        c = sqlite3.connect(self.tmp / "data/transcript_db.sqlite")
        self.assertEqual(c.execute("SELECT count(*) FROM docs").fetchone()[0], 1)
        self.assertGreater(c.execute("SELECT count(*) FROM human").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
