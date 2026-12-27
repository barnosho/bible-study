"""Small regressions for retrieval, voice attribution and segment auditing."""

from __future__ import annotations

import argparse
import io
import json
import sqlite3
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from tools.claims import quality, reader, run, store

SID = "abcd1234abcd1234"


def doc():
    return {
        "id": SID,
        "scope": "A simulated exchange for a retrieval test.",
        "arguments": [
            {
                "start": "0:02",
                "end": "0:09",
                "anchor": "the first speaker raises a question",
                "kind": "objection",
                "speaker": "Other presenter",
                "topic": "Faith and works",
                "claim": "The guest raises a challenge about works.",
                "grounds": "He cites Abraham.",
                "reasoning": "He asks how works can be excluded.",
                "objection": "Are works required?",
                "reply": "The main speaker answers later.",
                "references": ["James 2:21-24"],
                "caution": "",
            },
            {
                "start": "0:10",
                "end": "0:14",
                "anchor": "the second speaker answers it",
                "kind": "rebuttal",
                "speaker": "",
                "topic": "Justification",
                "claim": "The main speaker answers the challenge.",
                "grounds": "He compares two passages.",
                "reasoning": "He identifies two contexts.",
                "objection": "",
                "reply": "",
                "references": ["Romans 4"],
                "caution": "",
            },
        ],
    }


CUES = [
    (2.0, 9.0, "The first speaker raises a question."),
    (10.0, 14.0, "The second speaker answers it."),
]


@unittest.skipUnless((store.DIR.parent / "study.sqlite3").exists(), "Local KJV index missing")
class TestSearch(unittest.TestCase):
    def setUp(self):
        with patch.object(store, "DIR", Mock()), patch.object(store, "DB", ":memory:"):
            self.c = store.db(True)
        self.addCleanup(self.c.close)
        self.c.execute(
            """INSERT INTO sources(id,title,preacher,duration,vtt_url,flags,kind,availability)
           VALUES(?,?,?,14,'https://example.org/captions.vtt','[]','clip','available')""",
            (SID, "An exchange", "Main speaker"),
        )
        self.c.execute("INSERT INTO jobs(sid,lo,hi) values(?,0,14)", (SID,))
        store.store_result(self.c, SID, 0, "reader", doc(), {}, CUES)
        self.parser = argparse.ArgumentParser()
        reader.register(self.parser.add_subparsers(dest="command"))

    def query(self, *args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            reader.search(self.c, self.parser.parse_args(["arguments", *args]))
        return buf.getvalue()

    def test_anchored_items_remain_distinct_from_second_readings(self):
        item = doc()
        item["arguments"] = item["arguments"][1:]
        meta = {
            "id": SID,
            "lo": 0,
            "hi": 14,
            "duration": 14,
            "priority": 2,
            "flags": [],
            "kind": "clip",
        }
        self.assertNotEqual(int(SID[:8], 16) % 25, 0)
        run.record(self.c, meta, ("reader", item, {}, CUES, False))
        self.assertEqual(self.c.execute("SELECT stage FROM jobs").fetchone()[0], "indexed")
        self.assertIn("rebuttal", self.query("--status", "anchored"))
        self.assertIn("No matches", self.query("--status", "checked"))
        item["arguments"][0]["anchor"] = "an invented and unmatched locator"
        run.record(self.c, meta, ("reader", item, {}, CUES, False))
        self.assertEqual(self.c.execute("SELECT stage FROM jobs").fetchone()[0], "extracted")
        self.assertIn("No matches", self.query("--status", "anchored"))

    def test_empty_service_announcements_are_indexed_unless_flagged(self):
        cues = [
            (0.0, 7.0, "Please open your hymnal to number twenty."),
            (7.0, 14.0, "The evening service starts at six."),
        ]
        data = {
            "id": SID,
            "scope": "Only hymns and service announcements. No doctrinal arguments.",
            "arguments": [],
        }
        meta = {"id": SID, "lo": 0, "hi": 14, "duration": 14, "priority": 2, "kind": "clip"}
        for flags, stage in [([], "indexed"), (["speaker mismatch"], "extracted")]:
            with self.subTest(flags=flags):
                run.record(self.c, dict(meta, flags=flags), ("reader", data, {}, cues, False))
                self.assertEqual(self.c.execute("SELECT stage FROM jobs").fetchone()[0], stage)
                self.assertEqual(self.c.execute("SELECT count(*) FROM arguments").fetchone()[0], 0)

    def test_routing_requests_independent_read_for_multiple_voices(self):
        meta = {
            "id": SID,
            "lo": 0,
            "hi": 14,
            "duration": 14,
            "priority": 2,
            "flags": [],
            "kind": "clip",
        }
        run.record(self.c, meta, ("reader", doc(), {}, CUES, False))
        self.assertEqual(self.c.execute("SELECT stage FROM jobs").fetchone()[0], "extracted")
        self.assertIn("Other presenter", self.query("--status", "draft"))

    def test_speaker_and_recording_are_separate(self):
        self.assertIn("Other presenter", self.query("--preacher", "Main", "--kind", "objection"))
        self.assertNotIn("Other presenter", self.query("--speaker", "Main"))
        self.assertIn("rebuttal", self.query("--speaker", "Main"))
        self.assertNotIn("rebuttal", self.query("--speaker", "Other"))

    def test_passage_intersection_and_broad_references(self):
        self.assertIn("Other presenter", self.query("--reference", "James 2:22"))
        self.assertNotIn("Other presenter", self.query("--reference", "James 2:25"))
        self.assertIn("rebuttal", self.query("--reference", "Romans 4"))
        self.assertNotIn("rebuttal", self.query("--reference", "Romans 4:2"))
        self.assertIn("rebuttal", self.query("--reference", "Romans"))

    def test_fts_subject_and_checked_status(self):
        self.assertIn("Other presenter", self.query("Abraham", "--subject", "Faith and works"))
        self.assertIn("No matches", self.query("Abraham", "--status", "checked"))
        data = doc()
        data["arguments"].pop()
        data["audit"] = {"assessment": "Review example", "uncertain": False}
        store.store_result(self.c, SID, 0, "review", data, {}, CUES)
        self.assertIn("Other presenter", self.query("Abraham", "--status", "checked"))
        self.assertIn("No matches", self.query("contexts"))
        self.assertIn("No matches", self.query("--status", "draft"))

    def test_caption_only_dossier(self):
        out = reader.dossier(self.c, SID)
        self.assertIn("Captions only", out)
        self.assertIn("cue 00:02", out)
        self.assertNotIn("[Recording]", out)
        self.assertNotIn("#t=", out)

    def test_duplicate_check_requires_overlap(self):
        a, b = doc()["arguments"]
        self.assertFalse(quality.collisions(self.c, SID, 0, 14, [(1, 7, 2, a), (7, 8, 7, a)]))
        self.assertTrue(quality.collisions(self.c, SID, 0, 14, [(1, 7, 2, a), (6, 8, 7, a)]))
        self.assertFalse(quality.collisions(self.c, SID, 0, 14, [(1, 7, 2, a), (6, 8, 7, b)]))

    def test_review_with_attribution_problem_is_held(self):
        info = {"id": SID, "lo": 0, "hi": 14, "duration": 14}
        audit = {
            "id": SID,
            "remove": [],
            "replace_or_add": [],
            "uncertain": False,
            "assessment": "Check identity.",
            "label_findings": [
                {
                    "field": "preacher",
                    "proposed": "Guest",
                    "at": "00:02",
                    "anchor": "the first speaker raises a question",
                    "explanation": "A tentative change.",
                }
            ],
        }
        with patch.object(run.model, "review", return_value=(audit, {})):
            result = run.review_once(info, CUES, doc(), [])
        run.record(self.c, info, result)
        self.assertEqual(self.c.execute("SELECT stage FROM jobs").fetchone()[0], "held")
        self.assertIn("No matches", self.query("--status", "checked"))
        self.assertEqual(
            json.loads(self.c.execute("SELECT evidence FROM label_findings").fetchone()[0])[0][
                "located"
            ],
            "00:02",
        )
        self.assertEqual(
            self.c.execute("SELECT preacher FROM sources").fetchone()[0], "Main speaker"
        )

    def test_unsafe_dynamic_query_is_treated_as_words(self):
        self.assertIn("No matches", self.query('" OR xyz* -('))


if __name__ == "__main__":
    unittest.main()
