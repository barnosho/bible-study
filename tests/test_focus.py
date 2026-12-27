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
