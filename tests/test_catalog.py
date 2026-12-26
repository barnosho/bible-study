"""Cross-check archive, captions, labels and search index after a refresh."""

import json
import unittest

from tools import audit, core


@unittest.skipUnless(core.CAT.exists() and core.DB.exists(), "Run the archive sync and index first")
class Catalog(unittest.TestCase):
    def test_alignment(self):
        c = core.connect()
        entries = {r["id"]: r for r in core.catalog()}
        labels = {r["id"]: r for r in audit.read_labels()}
        rows = {r["id"]: r for r in c.execute("SELECT * FROM sermons")}
        self.assertEqual(set(entries), set(rows))
        self.assertEqual(set(labels), set(rows))
        for sid, r in rows.items():
            self.assertEqual(
                (r["title"], r["preacher"]), (labels[sid]["title"], labels[sid]["preacher"]), sid
            )
            self.assertTrue(r["preacher"].strip() and not r["preacher"].isdigit(), sid)
            if r["local"]:
                self.assertIsNone(r["excluded"], sid)
                self.assertIsNone(r["issue"], sid)
                self.assertTrue(core.caption_path(sid).is_file(), sid)
            if r["duplicate_of"]:
                original = rows[r["duplicate_of"]]
                self.assertEqual(original["digest"], r["digest"], sid)
                self.assertTrue(original["local"], sid)
                self.assertIsNone(original["duplicate_of"], sid)
        self.assertIsNone(
            c.execute("""SELECT p.sermon FROM passages p LEFT JOIN sermons s ON s.id=p.sermon
        WHERE s.local IS NOT 1 OR s.excluded IS NOT NULL OR s.duplicate_of IS NOT NULL LIMIT 1""").fetchone()
        )
        c.close()

    def test_reproducible_label_review(self):
        decisions = json.loads((core.ROOT / "curation" / "overrides.json").read_text())
        written = (core.ROOT / "curation" / "DECISIONS.md").read_text()
        review = (core.ROOT / "curation" / "REVIEW.md").read_text()
        for sid in decisions:
            self.assertIn(sid, written)
        for r in audit.read_labels(True):
            self.assertIn(r["id"], review)

    def test_locations(self):
        for r in core.catalog():
            for key in ("vtt_url", "url"):
                if r.get(key):
                    self.assertTrue(r[key].startswith("https://www.kjv1611only.com/video/"), r[key])


if __name__ == "__main__":
    unittest.main()
