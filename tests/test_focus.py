"""Protect coverage and the boundary between selected and searchable sections."""

import unittest
from unittest.mock import Mock, patch

from tools.claims import focus, reader, run, store


class TestFocus(unittest.TestCase):
    def test_select_covers_unseen_combinations_and_keeps_flags(self):
        def section(name, stage="queued", flags="[]"):
            return dict(
                sid=name,
                lo=0,
                revision="a",
                stage=stage,
                priority=2,
                flags=flags,
                kind="recording",
                preacher="A",
            )

        rows = [
            section("prior", "done"),
            section("one"),
            section("two"),
            section("both"),
            section("flagged", flags='["check attribution"]'),
            section("none"),
        ]
        chosen, size, required = focus.select(
            rows, [{"a"}, {"a", "b"}, {"c"}, {"b", "c"}, set(), set()]
        )
        self.assertEqual((size, required), (2, 1))
        self.assertEqual([x[0] for x in chosen], ["flagged", "both"])

    def test_queue_never_expands_after_selected_work_is_done(self):
        with patch.object(store, "DIR", Mock()), patch.object(store, "DB", ":memory:"):
            c = store.db(True)
        self.addCleanup(c.close)
        for sid, stage in [("one", "deferred"), ("two", "queued")]:
            c.execute("INSERT INTO sources(id,flags,revision) VALUES(?,'[]','r')", (sid,))
            c.execute("INSERT INTO jobs(sid,lo,hi,stage) VALUES(?,0,25,?)", (sid, stage))
        c.execute("INSERT INTO focus VALUES('two',0,1,1,'additional combinations','r')")
        self.assertEqual(run.choose(c, [], False, 1)["id"], "two")
        self.assertEqual(reader.focused_sections(c), {"two": (1, 0, 1, 0, 0)})
        c.execute("UPDATE jobs SET stage='indexed' where sid='two'")
        self.assertIsNone(run.choose(c, [], False, 5))

    def test_drain_matches_selection_without_skipping_delayed_jobs_or_reviews(self):
        with patch.object(store, "DIR", Mock()), patch.object(store, "DB", ":memory:"):
            c = store.db(True)
        self.addCleanup(c.close)
        c.execute("INSERT INTO sources(id,flags,revision) VALUES('one','[]','r')")
        c.execute("INSERT INTO jobs(sid,lo,hi) VALUES('one',0,25)")
        self.assertTrue(run.pending(c))
        c.execute("INSERT INTO focus VALUES('one',0,1,1,'additional combinations','old')")
        self.assertFalse(run.pending(c))
        c.execute("UPDATE focus SET revision='r'")
        c.execute("UPDATE jobs SET after=1e12")
        self.assertTrue(run.pending(c))
        c.execute("UPDATE jobs SET stage='indexed'")
        c.execute("INSERT INTO jobs(sid,lo,hi) VALUES('one',25,50)")
        self.assertIsNone(run.choose(c, [], False, 5))
        self.assertFalse(run.pending(c))
        c.execute("UPDATE jobs SET stage='extracted' WHERE lo=25")
        self.assertTrue(run.pending(c))
        self.assertEqual(run.choose(c, [], True, 5)["lo"], 25)
