"""Small offline regression suite against the actual personal library and timed sources."""

import csv
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from bible import reference, select_sermon
from tools import core, labels, quality, topics


class Tools(unittest.TestCase):
    def test_caption_timing(self):
        raw = "WEBVTT\r\n\r\n1\r\n01:03:00.500 --> 01:03:02.000 align:start\r\n<v preacher>line one\r\nline two &amp; three\r\n\r\n2\r\n01:03:02.000 --> 01:03:04.000\r\nnext\r\n"
        self.assertEqual(
            list(core.cues(raw)),
            [(3780.5, 3782.0, "line one line two & three"), (3782.0, 3784.0, "next")],
        )
        self.assertEqual(core.clock(3780.5), "1:03:00")

    def test_isolated_index(self):
        with tempfile.TemporaryDirectory() as d:
            c = core.connect(Path(d) / "study.sqlite3", True)
            c.execute("INSERT INTO passages VALUES(1,'id',0,50,'one faith')")
            c.execute("INSERT INTO spoken(rowid,body) VALUES(1,'one faith')")
            self.assertEqual(
                c.execute("SELECT count(*) FROM spoken WHERE spoken MATCH 'oneness'").fetchone()[0],
                0,
            )
            c.execute("DELETE FROM passages")
            self.assertEqual(
                c.execute("SELECT count(*) FROM spoken WHERE spoken MATCH 'faith'").fetchone()[0], 0
            )
            c.close()

    def test_usable_content(self):
        for body in [". " * 1800, "Thank you for watching! " * 300, "[Music] " * 120]:
            self.assertIsNotNone(quality.issue(body))
        self.assertIsNone(quality.issue("Please turn in your Bibles to Romans chapter four."))

    def test_aliases_and_speakers(self):
        self.assertEqual(labels.name("Pastor Steven L. Anderson"), "Steven Anderson")
        self.assertEqual(labels.name("Bro. Dillon Awes"), "Dillon Awes")
        self.assertNotEqual(labels.name("Remy Thompson"), labels.name("Pastor Thompson"))
        self.assertEqual(
            labels.announced(
                "The title of my sermon tonight is The Reins and the Heart. The Reins and the Heart."
            ),
            ("The Reins and the Heart", True),
        )

    def test_local_links(self):
        for p in (
            list(core.ROOT.glob("*.md"))
            + list((core.ROOT / "doctrine").glob("*.md"))
            + list((core.ROOT / "curation").glob("*.md"))
            + [core.ROOT / "arguments" / name for name in ("README.md", "SELECTION.md")]
        ):
            for url in re.findall(r"\]\(([^)]+)\)", p.read_text()):
                if not url.startswith(("https:", "http:", "#")):
                    self.assertTrue((p.parent / url).is_file(), (p, url))


@unittest.skipUnless(core.DB.exists(), "Build the local index with python3 bible.py index")
class Library(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = core.connect()

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def run_query(self, *args):
        return subprocess.check_output(
            [sys.executable, str(core.ROOT / "bible.py"), *args], text=True
        )

    def test_verse_lookup(self):
        self.assertEqual(self.c.execute("SELECT count(*) FROM verses").fetchone()[0], 31102)
        self.assertEqual(reference(self.c, "First John 5:7")[4][0]["book"], "1 John")
        self.assertEqual(reference(self.c, "Psalm 119")[4][-1]["verse"], 176)
        self.assertIn("worketh not", reference(self.c, "Romans 4:5")[4][0]["text"])
        self.assertIn("Acts 8:37", self.run_query("read", "Acts 8:37"))
        with self.assertRaises(ValueError):
            reference(self.c, "Romans 4:55")
        with self.assertRaises(ValueError):
            reference(self.c, "Romans 5:9-4")

    def test_passage_discovery(self):
        phrase = self.run_query(
            "search", "justified by works", "--id", "0f8a90460872824a", "--phrase"
        )
        self.assertIn("James 2", phrase)
        objection = self.run_query("context", "0f8a90460872824a", "14:54", "15:05")
        answer = self.run_query("context", "0f8a90460872824a", "17:16", "17:30")
        self.assertIn("what they'll say", objection)
        self.assertIn("before man", answer)
        sides = self.run_query("verse", "Ephesians 4:5", "--diverse", "--full", "-n", "2")
        self.assertIn("Anderson", sides)
        self.assertIn("Mejia", sides)
        self.assertIn("doctrine/local-church.md", self.run_query("topics", "one baptism"))

    def test_studies(self):
        ids = set()
        ranges = 0
        for path in (core.ROOT / "doctrine").glob("*.md"):
            for line in path.read_text().splitlines():
                if ".vtt)" not in line:
                    continue
                match = re.search(r"\b([0-9a-f]{16})\b", line)
                self.assertIsNotNone(match, f"Missing recording ID for VTT citation in {path}: {line}")
                sid = match[1]
                row = select_sermon(self.c, sid)
                self.assertTrue(row["local"], (path, sid))
                self.assertIn(row["vtt_url"], line, (path, sid))
                ids.add(sid)
                for start, stop in re.findall(r"((?:\d+:)?\d+:\d\d)[–-]((?:\d+:)?\d+:\d\d)", line):
                    self.assertLess(core.timecode(start), core.timecode(stop))
                    self.assertLessEqual(
                        core.timecode(stop), row["duration"] + 1, (path, sid, stop)
                    )
                    ranges += 1
        self.assertGreaterEqual(len(ids), 40)
        self.assertGreaterEqual(ranges, 71)

    def test_topics_and_citations(self):
        for x in topics.topics():
            if x["study"]:
                self.assertTrue((core.ROOT / "doctrine" / (x["study"] + ".md")).exists())
            for ref in x["passages"]:
                reference(self.c, ref)
        with (core.ROOT / "curation" / "links.tsv").open() as f:
            for x in csv.DictReader(f, delimiter="\t"):
                reference(self.c, x["reference"])
                s = select_sermon(self.c, x["id"])
                self.assertLess(core.timecode(x["at"]), s["duration"])
                self.assertIn(x["id"], (core.ROOT / "doctrine" / (x["study"] + ".md")).read_text())

    def test_decisions(self):
        for sid, x in json.loads(labels.OVERRIDES.read_text()).items():
            r = select_sermon(self.c, sid)
            self.assertTrue(r["local"], sid)
            t = core.timecode(x["at"])
            near = " ".join(
                s
                for a, b, s in core.read_caption(core.caption_path(sid))
                if a <= t + 35 and b >= t - 5
            )
            self.assertIn(core.norm(x["evidence"]), core.norm(near), sid)
            if "title" in x:
                self.assertEqual(r["title"], x["title"], sid)
            if "preacher" in x:
                self.assertEqual(r["preacher"], labels.name(x["preacher"]), sid)
        self.assertEqual(select_sermon(self.c, "5814a8da1455a104")["title"], "The Sin of Stupidity")

    def test_foreign_keys(self):
        self.assertIsNone(self.c.execute("PRAGMA foreign_key_check").fetchone())


if __name__ == "__main__":
    unittest.main()
