"""Offline fixtures for catalog refresh, caption replacement and report generation."""

import gzip
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from tools import build, core, quality, sync


def recording(name):
    stem = "02preaching/Example/" + name
    return sync.base_row(stem, sync.BASE + stem + ".mp4", sync.BASE + stem + ".vtt", size=100)


class Import(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = core.connect(self.root / "study.sqlite3", write=True)
        self.addCleanup(self.db.close)
        self.record = recording("First")
        self.sid = self.record["id"]
        with self.db:
            self.db.execute("INSERT INTO sermons(id,title) VALUES(?, 'original')", (self.sid,))

    def test_bad_catalog_rolls_back_index(self):
        path = self.root / "catalog.jsonl"
        with patch.object(core, "CAT", path), patch.object(build, "CAT", path):
            for rows in ([], [self.record] * 2, [self.record, dict(self.record, id="bad")]):
                path.write_bytes(sync.jsonlines(rows))
                with self.assertRaises(ValueError):
                    build.inventory(self.db)
                self.assertEqual(
                    [tuple(r) for r in self.db.execute("SELECT id,title,excluded FROM sermons")],
                    [(self.sid, "original", None)],
                )
            path.write_bytes(sync.jsonlines([self.record]))
            build.inventory(self.db)
            self.assertEqual(self.db.execute("SELECT title FROM sermons").fetchone()[0], "First")

    def test_truncated_listing_keeps_missing_files_until_complete_scan(self):
        old = {r["id"]: r for r in (self.record, recording("Second"), recording("Third"))}
        partial = dict(self.record, vtt_url=None, size=0)
        changed = dict(recording("Second"), size=200, modified="new")
        rows = sync.merge_web([partial, changed], {}, {self.record["folder"]}, old)
        result = {r["id"]: r for r in rows}
        self.assertEqual(result.keys(), old.keys())
        self.assertEqual(result[self.sid]["vtt_url"], self.record["vtt_url"])
        self.assertEqual(result[changed["id"]]["size"], 200)
        self.assertEqual(sync.merge_web([], {}, set(), old), [])

    def test_invalid_replacement_preserves_cached_file(self):
        with patch.object(sync, "LIB", self.root):
            path = sync.dest(self.record)
            original = b"WEBVTT\n\n00:00.000 --> 00:01.000\noriginal caption with at least six words\n"
            sync.atomic(path, gzip.compress(original))
            for bad in (
                b"00:00.000 --> 00:01.000\n\n",
                b"00:02.000 --> 00:01.000\nbackwards\n",
                original + b"\n00:90.000 --> 00:91.000\ninvalid seconds\n",
                b"00:00.000 --> 00:01.000\nCaptions unavailable.\n",
                b"00:00.000 --> 00:01.000\n" + b"Please wait. " * 50,
            ):
                with patch.object(sync, "fetch", return_value=bad), self.assertRaises(ValueError):
                    sync.get_caption(dict(self.record, size=len(bad)))
                self.assertEqual(gzip.decompress(path.read_bytes()), original)
            revised = original.replace(b"original", b"revised")
            with patch.object(sync, "fetch", return_value=revised):
                sync.get_caption(dict(self.record, size=len(revised)))
            self.assertEqual(gzip.decompress(path.read_bytes()), revised)

    def test_bad_quality_replacement_remains_pending_for_retry(self):
        old = b"00:00.000 --> 00:01.000\nThis is the original usable caption text.\n"
        bad = b"00:00.000 --> 00:01.000\nCaptions unavailable.\n"
        revisions = self.root / "caption-revisions.json"
        revisions.write_text(json.dumps({self.sid: "old"}))
        row = dict(self.record, size=len(bad), modified="new")
        with patch.object(sync, "LIB", self.root), patch.object(sync, "fetch", return_value=bad):
            path = sync.dest(row)
            sync.atomic(path, gzip.compress(old))
            sync.download([row], workers=1)
            report = json.loads((self.root / "progress.json").read_text())
            self.assertIn("Fewer than six words", report["failures"][self.sid])
            self.assertEqual(json.loads(revisions.read_text()), {self.sid: "old"})
            self.assertEqual(gzip.decompress(path.read_bytes()), old)
            self.assertFalse(sync.cached(row, json.loads(revisions.read_text())))

    def test_failed_or_interrupted_verification_is_retried_on_resume(self):
        body = b"00:00.000 --> 00:01.000\nThis is the original usable caption text.\n"
        row = dict(self.record, size=len(body), modified="new")
        damaged = bytearray(gzip.compress(body))
        damaged[-8] ^= 1  # Bad CRC, but correct uncompressed size in the footer.
        with patch.object(sync, "LIB", self.root):
            path = sync.dest(row)
            for error in (OSError("offline"), KeyboardInterrupt()):
                with self.subTest(error=type(error).__name__):
                    sync.atomic(path, damaged)
                    with patch.object(sync, "fetch", side_effect=error):
                        if isinstance(error, KeyboardInterrupt):
                            with self.assertRaises(KeyboardInterrupt):
                                sync.download([row], workers=1, verify=True)
                        else:
                            sync.download([row], workers=1, verify=True)
                    with patch.object(sync, "fetch", return_value=body) as fetch:
                        sync.download([row], workers=1)
                        fetch.assert_called_once_with(row["vtt_url"])
                    self.assertEqual(gzip.decompress(path.read_bytes()), body)
                    self.assertFalse(json.loads((self.root / "progress.json").read_text())["failures"])

    def test_interrupted_cache_scan_rechecks_failed_crc_on_resume(self):
        body = b"00:00.000 --> 00:01.000\nThis is the original usable caption text.\n"
        rows = [dict(row, size=len(body)) for row in (self.record, recording("Second"))]
        damaged = bytearray(gzip.compress(body))
        damaged[-8] ^= 1
        cached = sync.cached

        def interrupt_second(row, revisions, verify=False):
            if row is rows[1]:
                raise KeyboardInterrupt
            return cached(row, revisions, verify)

        with patch.object(sync, "LIB", self.root):
            sync.atomic(sync.dest(rows[0]), damaged)
            sync.atomic(sync.dest(rows[1]), gzip.compress(body))
            with patch.object(sync, "cached", interrupt_second), self.assertRaises(KeyboardInterrupt):
                sync.download(rows, workers=1, verify=True)
            with patch.object(sync, "fetch", return_value=body) as fetch:
                sync.download(rows, workers=1)
                fetch.assert_called_once_with(rows[0]["vtt_url"])
            self.assertEqual(gzip.decompress(sync.dest(rows[0]).read_bytes()), body)
            self.assertFalse(json.loads((self.root / "progress.json").read_text())["pending_verification"])

    def test_revision_appearing_after_undated_caption_forces_refresh(self):
        body = b"00:00.000 --> 00:01.000\nThis is the original usable caption text.\n"
        row = dict(self.record, size=len(body), modified="new")
        with patch.object(sync, "LIB", self.root):
            sync.atomic(sync.dest(row), gzip.compress(body))
            self.assertFalse(sync.cached(row, {self.sid: None}))
            self.assertTrue(sync.cached(row, {self.sid: "new"}))

    def test_transient_read_failure_preserves_searchable_caption_until_retry(self):
        path = self.root / "caption.gz"
        raw = b"00:00.000 --> 00:01.000\nThe original usable caption is here.\n"
        path.write_bytes(gzip.compress(raw))
        with self.db:
            self.db.execute("UPDATE sermons SET vtt_url='test'")
            build.index_one(self.db, core.Matcher([]), self.sid, path, 1)
        path.write_bytes(gzip.compress(raw.replace(b"original", b"updated")))
        stamp = path.stat().st_mtime_ns
        with patch.object(build, "read_caption", side_effect=PermissionError("transient")):
            with self.assertRaises(PermissionError), self.db:
                build.index_one(self.db, core.Matcher([]), self.sid, path, stamp)
        search = "SELECT 1 FROM spoken WHERE spoken MATCH ?"
        self.assertIsNotNone(self.db.execute(search, ("original",)).fetchone())
        with patch.object(build, "caption_path", return_value=path):
            retry = list(build.queue(self.db))
        self.assertEqual(retry, [(self.sid, path, stamp)])
        with self.db:
            build.index_one(self.db, core.Matcher([]), *retry[0])
        self.assertIsNone(self.db.execute(search, ("original",)).fetchone())
        self.assertIsNotNone(self.db.execute(search, ("updated",)).fetchone())

    @unittest.skipUnless(os.name == "posix", "The archive indexer uses POSIX file locking")
    def test_follow_waits_for_sync_lock_and_rescans_after_release(self):
        import fcntl

        # A previous progress report may still say finished during the next discovery.
        (self.root / "progress.json").write_text(json.dumps({"finished": True}))
        path = self.root / "last-caption.gz"
        with self.db:
            self.db.execute("UPDATE sermons SET vtt_url='test'")
        with (self.root / ".sync.lock").open("a") as writer:
            fcntl.flock(writer, fcntl.LOCK_EX)

            def finish_sync(_):
                data = b"00:00.000 --> 00:01.000\nThe last caption arrived during the scan.\n"
                path.write_bytes(gzip.compress(data))
                fcntl.flock(writer, fcntl.LOCK_UN)

            index = core.connect(self.root / "study.sqlite3", write=True)
            with patch.object(build, "LIB", self.root), patch.object(build, "connect", return_value=index), \
                 patch.object(build, "scripture"), patch.object(build, "inventory"), \
                 patch.object(build, "caption_path", return_value=path), \
                 patch.object(build, "verses", return_value=[]), \
                 patch.object(build.time, "sleep", side_effect=finish_sync) as sleep:
                build.build(follow=True)
                sleep.assert_called_once()
        self.assertIsNotNone(self.db.execute("SELECT 1 FROM spoken WHERE spoken MATCH 'last'").fetchone())

    @unittest.skipUnless(os.name == "posix", "The archive sync uses POSIX file locking")
    def test_direct_script_imports_from_outside_project(self):
        subprocess.run(
            [sys.executable, "-B", "-I", str(core.ROOT / "tools" / "sync.py"), "--help"],
            cwd=self.root, check=True, stdout=subprocess.PIPE,
        )

    def test_reindex_cannot_restore_withheld_caption(self):
        path = self.root / "caption.gz"
        path.write_bytes(gzip.compress(b"00:00.000 --> 00:01.000\nboilerplate\n"))
        for _ in range(2):
            with self.db:
                build.index_one(self.db, core.Matcher([]), self.sid, path, path.stat().st_mtime_ns)
            self.assertEqual(quality.check(self.db), [(self.sid, "Fewer than six words")])
            self.assertIsNone(self.db.execute("SELECT 1 FROM passages").fetchone())
            self.assertIsNone(
                self.db.execute("SELECT 1 FROM spoken WHERE spoken MATCH 'boilerplate'").fetchone()
            )

    def test_bad_deflate_stream_is_withheld(self):
        path = self.root / "caption.gz"
        # A gzip header followed by a reserved DEFLATE block type.
        path.write_bytes(b"\x1f\x8b\x08" + bytes(7) + b"\x07")
        with self.db:
            build.index_one(self.db, core.Matcher([]), self.sid, path, path.stat().st_mtime_ns)
        local, issue = self.db.execute("SELECT local,issue FROM sermons").fetchone()
        self.assertEqual(local, 0)
        self.assertTrue(issue)

    def test_mixed_case_references_across_passage_boundaries(self):
        matcher = core.Matcher([(45, "Romans", 4, 2, "This is an isolated sentence with eight words")])
        self.assertIn((45, 4, 2, "reference"), matcher.find("4:2", "Romans "))
        self.assertIn(
            (45, 4, 2, "wording"), matcher.find("sentence with eight words", "This is an isolated ")
        )

    @unittest.skipUnless(os.name == "posix", "The archive indexer uses POSIX file locking")
    def test_offline_index_and_reports(self):
        shutil.copytree(
            core.ROOT / "tools", self.root / "tools", ignore=shutil.ignore_patterns("__pycache__")
        )
        for name in ("bible.py", "scripture/kjv.tsv", "curation/topics.tsv"):
            (self.root / name).parent.mkdir(exist_ok=True)
            shutil.copyfile(core.ROOT / name, self.root / name)
        override = {"at": "00:00", "evidence": "original text", "title": "Checked", "reason": "test"}
        (self.root / "curation/overrides.json").write_text(json.dumps({self.sid: override}))
        reports = ["curation/DECISIONS.md", "curation/REVIEW.md", "COVERAGE.md", "TOPICS.md"]
        for name in reports:
            (self.root / name).write_text("preserve")

        def run(command):
            subprocess.run(
                [sys.executable, "bible.py", command],
                cwd=self.root,
                check=True,
                stdout=subprocess.PIPE,
            )

        lib = self.root / "library"
        catalog = lib / "catalog.jsonl"
        for command in ("index", "labels", "map", "index"):
            if command == "map":
                catalog.write_bytes(sync.jsonlines([self.record]))
            run(command)
            for name in reports:
                self.assertEqual((self.root / name).read_text(), "preserve", name)

        other = recording("Second")
        data = gzip.compress(b"00:00.000 --> 00:01.000\noriginal text with at least six words\n")
        with patch.object(sync, "LIB", lib):
            sync.atomic(sync.dest(self.record), data)
            sync.atomic(sync.dest(other), data)
        catalog.write_bytes(sync.jsonlines([self.record, other]))
        run("index")
        decisions = (self.root / "curation/DECISIONS.md").read_text()
        self.assertIn("Checked", decisions)
        with closing(sqlite3.connect(lib / "study.sqlite3")) as db:
            owner = db.execute("SELECT id FROM sermons WHERE duplicate_of IS NULL").fetchone()[0]
            remaining = other if owner == self.sid else self.record
        catalog.write_bytes(sync.jsonlines([remaining]))
        run("index")
        with closing(sqlite3.connect(lib / "study.sqlite3")) as db:
            self.assertEqual(
                db.execute("SELECT id,local,duplicate_of FROM sermons").fetchall(),
                [(remaining["id"], 1, None)],
            )
            self.assertEqual(db.execute("SELECT sermon FROM passages").fetchall(), [(remaining["id"],)])
        self.assertEqual((self.root / "curation/DECISIONS.md").read_text(), decisions)
        self.assertIn("| Catalog entries | 1 |", (self.root / "COVERAGE.md").read_text())
