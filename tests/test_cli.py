"""CLI regressions using small, offline indexes."""

import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import bible
from tools import core


class CommandTests(unittest.TestCase):
    def test_bad_ids_are_rejected_before_opening_indexes(self):
        for args in (
            ["search", "test", "--id", ""], ["titles", "--id", "zzzz"],
            ["context", "abc", "0:00"], ["arguments", "--id", ""], ["dossier", "a" * 17],
        ):
            with self.subTest(args=args), patch.object(bible, "connect") as connect, \
                    patch("tools.claims.reader.execute") as execute:
                with self.assertRaisesRegex(ValueError, "sermon ID"):
                    self.cli(*args)
                connect.assert_not_called()
                execute.assert_not_called()

    def test_reference_boundaries(self):
        names = core.book_names([(45, "Romans"), (62, "1 John")])
        self.assertEqual(core.parse_ref("Rom. 4", names), (45, 4, 1, 999))
        self.assertEqual(core.parse_ref("First John 5:7–8", names), (62, 5, 7, 8))
        for query in ("Romans -1", "Romans 4:2-999", "Romans 4:999", "Romans " + "9" * 50):
            with self.subTest(query=query), self.assertRaises(ValueError):
                core.parse_ref(query, names)

    def index(self):
        c = core.connect(Path(":memory:"), write=True)
        self.addCleanup(c.close)
        c.execute("INSERT INTO verses VALUES(45, 'Romans', 4, 2, 'test verse')")
        c.executemany(
            "INSERT INTO sermons(id,title,preacher,folder,duration,local,duplicate_of) "
            "VALUES(?,?,?,'folder',25000,1,?)",
            [
                ("a" * 16, "First Sermon", "Alpha", None),
                ("b" * 16, "Second Sermon", "Beta", None),
                ("c" * 16, "Copy", "Gamma", "a" * 16),
            ],
        )
        # One sermon outranks the other for more than 300 consecutive passages.
        for n in range(1, 305):
            text = "test" if n < 304 else "test with several extra words"
            sid = "a" * 16 if n < 304 else "b" * 16
            c.execute("INSERT INTO passages VALUES(?,?,?,?,?)", (n, sid, n * 70, n * 70 + 60, text))
            c.execute("INSERT INTO spoken(rowid,body) VALUES(?,?)", (n, text))
            c.execute("INSERT INTO refs VALUES(?,45,4,2,'reference')", (n,))
        return c

    def cli(self, *args):
        buf = io.StringIO()
        with patch.object(sys, "argv", ["bible.py", *args]), redirect_stdout(buf):
            bible.main()
        return buf.getvalue()

    def search(self, *args):
        with patch.object(bible, "connect", return_value=self.index()), \
             patch.object(bible, "flagged", return_value={}), \
             patch("tools.audit.reviewed", return_value=()):
            return self.cli(*args)

    def test_limit_counts_distinct_results(self):
        for command, query in (("search", "test"), ("verse", "Romans 4:2")):
            for flags in ([], ["--diverse"], ["--preacher", "a", "--diverse"]):
                with self.subTest(command=command, flags=flags):
                    out = self.search(command, query, "-n", "2", *flags)
                    self.assertEqual(out.count("Alpha"), 1)
                    self.assertEqual(out.count("Beta"), 1)

    def test_title_lookup_preserves_duplicate_listing(self):
        out = self.search("titles", "--id", "cccc")
        self.assertIn("Gamma  ·  Copy", out)
        self.assertIn("Same transcript as " + "a" * 16, out)
        self.assertIn("First Sermon", self.search("search", "test", "--id", "cccc"))
        matched = self.search("search", "test", "--id", "cccc", "--preacher", "Alpha", "--diverse")
        self.assertIn("First Sermon", matched)

    def test_related_works_without_optional_vectors(self):
        with patch("tools.semantic.BIN", Path("missing-binary")):
            out = self.search("related", "First")
        self.assertIn("First Sermon", out)
        self.assertNotIn("Second Sermon", out)

    def test_bundled_scripture_without_sermon_library(self):
        with patch.object(bible, "DB", Path("missing-database")):
            verse = self.cli("read", "Romans 4:2")
            self.assertTrue(verse.startswith("Romans 4:2  "))
            self.assertEqual(verse, self.cli("find", "but not before God", "--phrase"))
