"""Regression tests for the argument queue. A live library is opened only for reading."""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

if __package__ in ("", None):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import audit, core
from tools.claims import model, quality, run, store

SID = "a" * 16
ROW = {
    "id": SID,
    "title": "Synthetic test recording",
    "preacher": "Test speaker",
    "kind": "recording",
    "flags": [],
    "duration": 120,
}
CUES = [
    (3.0, 7.5, "Read this passage with care."),
    (10.0, 13.0, "A promise, the speaker says,"),
    (13.0, 16.0, "requires context before interpretation."),
    (20.0, 24.0, "This example closes the section."),
    (73.0, 77.0, "Read this passage with care."),
]


def item(**changes):
    values = {
        "start": "00:10",
        "end": "00:16",
        "anchor": "the speaker says requires context",
        "topic": "Test topic",
        "kind": "interpretation",
        "claim": "This example requires context.",
        "grounds": "The example refers to preceding material.",
        "reasoning": "A full reading identifies what the example refers to.",
        "references": [],
        "objection": "",
        "reply": "",
        "speaker": "",
        "caution": "",
    }
    return dict(values, **changes)


def document(*claims):
    return {"id": SID, "scope": "A synthetic example for testing.", "arguments": list(claims)}


class TestAnchors(unittest.TestCase):
    def test_exact_words_across_caption_boundary(self):
        evidence = store.Evidence(CUES)
        self.assertEqual(evidence.locate("THE SPEAKER says, requires context", 10, 16), 10)
        self.assertEqual(evidence.locate("a promise the speaker", 10, 13), 10)

    def test_nearest_timed_occurrence(self):
        evidence = store.Evidence(CUES)
        self.assertEqual(evidence.locate("Read this passage with care", 73, 77), 73)
        with self.assertRaises(ValueError):
            evidence.locate("Read this passage with care", 32, 54)

    def test_prefer_nearest_even_if_both_spans_overlap(self):
        evidence = store.Evidence(
            [(1, 4, "A repeated phrase occurs here"), (4, 8, "A repeated phrase occurs here")]
        )
        self.assertEqual(evidence.locate("a repeated phrase occurs here", 4, 8), 4)

    def test_anchor_must_be_consecutive_whole_words(self):
        evidence = store.Evidence(CUES)
        for anchor in (
            "",
            "!!!",
            "the speaker says",
            "he speaker says requires context",
            "the speaker says requires con",
            "a promise the speaker requires",
            "the speak er says requires context",
        ):
            with self.subTest(anchor=anchor), self.assertRaises(ValueError):
                evidence.locate(anchor, 10, 16)

    def test_ten_word_limit(self):
        words = "one two three four five six seven eight nine ten eleven"
        evidence = store.Evidence([(1, 10, words)])
        self.assertEqual(evidence.locate(words.rsplit(" ", 1)[0], 1, 10), 1)
        with self.assertRaises(ValueError):
            evidence.locate(words, 1, 10)


class TestIntervalsAndSchema(unittest.TestCase):
    def test_cues_use_the_recording_clock(self):
        text = model.text_block(
            [
                (1, 2, "outside"),
                (1401, 1402, "before"),
                (1500, 1501, "inside"),
                (3050, 3051, "after"),
                (3101, 3102, "outside"),
            ],
            1500,
            3000,
        )
        self.assertNotIn("outside", text)
        self.assertIn("23:21 before", text)
        self.assertIn("25:00 inside", text)
        self.assertIn("50:50 after", text)

    def test_schema_parity_between_reader_and_reviewer(self):
        reader = json.loads(model.SCHEMA.read_text())["properties"]["arguments"]["items"]
        review = json.loads((model.HERE / "review.json").read_text())
        replacement = review["properties"]["replace_or_add"]["items"]
        self.assertEqual(set(item()), set(reader["required"]))
        self.assertEqual(reader, replacement)

    def test_missing_identity_or_scope_is_fatal(self):
        for change in ({"id": "b" * 16}, {"scope": " "}, {"arguments": None}, {"scope": 2}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                store.validate(dict(document(), **change), ROW, 0, 120, CUES)
        self.assertEqual(store.validate(document(), ROW, 0, 120, CUES), ([], []))

    def test_one_bad_item_does_not_replace_valid_evidence(self):
        for bad in (
            None,
            {},
            item(extra="surprise"),
            item(kind="other"),
            item(claim=" "),
            item(grounds=""),
            item(reasoning=None),
            item(references="John 1:1"),
            item(references=[False]),
            item(anchor="four words never spoken"),
            item(start="00:68"),
            item(start="00:17", end="00:16"),
        ):
            with self.subTest(bad=bad):
                valid, issues = store.validate(document(item(), bad), ROW, 0, 120, CUES)
                self.assertEqual(len(valid), 1)
                self.assertEqual(valid[0][0:3], (10, 16, 10))
                self.assertEqual([x[0] for x in issues], [1])

    def test_half_open_claim_ownership_with_adjacent_context(self):
        # The same sentence can be visible in both jobs but belongs to exactly one.
        at_start = item(start="00:10", end="00:16")
        at_end = item(start="00:20", end="00:24", anchor="This example closes the section")
        earlier = item(start="00:03", end="00:11", anchor="Read this passage with care")
        valid, issues = store.validate(document(at_start, at_end, earlier), ROW, 10, 20, CUES)
        self.assertEqual([x[0] for x in valid], [10])
        self.assertEqual([x[0] for x in issues], [1, 2])
        valid, issues = store.validate(document(at_end), ROW, 20, 30, CUES)
        self.assertEqual(len(valid), 1)
        self.assertFalse(issues)
        # Grounds or reply may continue into the adjacent context.
        valid, issues = store.validate(document(at_start), ROW, 10, 12, CUES)
        self.assertEqual(len(valid), 1)
        self.assertFalse(issues)

    def test_raw_times_are_checked_before_rounding(self):
        for start, end in (("00:10.7", "00:10.3"), ("00:10.5", "00:10.5"), ("00:09.99", "00:11.2")):
            with self.subTest(start=start, end=end):
                bad = item(start=start, end=end, anchor="a promise the speaker")
                valid, issues = store.validate(document(bad), ROW, 10, 20, CUES)
                self.assertEqual(valid, [])
                self.assertEqual(len(issues), 1)

    def test_no_evidence_outside_supplied_context_or_duration(self):
        doc = document(item(end="02:03"))
        valid, issues = store.validate(doc, ROW, 0, 120, CUES)
        self.assertFalse(valid)
        self.assertTrue(issues)
        valid, issues = store.validate(doc, dict(ROW, duration=400), 0, 15, CUES)
        self.assertFalse(valid)
        self.assertTrue(issues)

    def test_no_model_call_for_nonlexical_target(self):
        row = dict(ROW, lo=10, hi=20, stage="queued")
        lines = [(7, 9, "context only"), (11, 12, "..."), (19, 20, "123")]
        with (
            patch.object(run, "read_caption", return_value=lines),
            patch.object(model, "extract") as fn,
        ):
            phase, data, *_ = run.run_one(row)
        self.assertEqual(phase, "gap")
        self.assertEqual(data["arguments"], [])
        fn.assert_not_called()

    def test_service_skip_checks_current_cues_and_review_receives_the_marker(self):
        row = dict(ROW, lo=10, hi=20, priority=2)
        data = dict(document(), scope="Service announcements.")
        lines = [
            (2, 8, "We should all pray because the Bible teaches us to pray."),
            (11, 16, "The service starts at six this evening."),
        ]
        self.assertFalse(run.needs_audit(row, data, [], [], lines))
        lines[1] = (11, 16, "We should all pray because the Bible teaches us to pray.")
        self.assertTrue(run.needs_audit(row, data, [], [], lines))
        audit = dict(id=SID, remove=[], replace_or_add=[], uncertain=False, assessment="Checked")
        with (
            patch.object(run, "kjv_context", return_value=""),
            patch.object(model, "review", return_value=(audit, {})) as review,
        ):
            run.review_once(row, lines, data, [])
        markers = review.call_args.args[4]["uncovered_markers"]
        self.assertIn(["00:11", "reason"], markers)
        self.assertTrue(all(t == "00:11" for t, tag in markers))

    def test_review_cannot_delete_a_claim_using_a_boolean_or_fraction(self):
        row = dict(ROW, lo=0, hi=120)
        for remove in ([False], [0.5], "0"):
            audit = dict(id=SID, remove=remove, replace_or_add=[], uncertain=False, assessment="OK")
            data = document(item())
            with (
                self.subTest(remove=remove),
                patch.object(run, "kjv_context", return_value=""),
                patch.object(model, "review", return_value=(audit, {})),
                self.assertRaisesRegex(ValueError, "Invalid review indexes"),
            ):
                run.review_once(row, CUES, data, [])
            self.assertEqual(data, document(item()))


@unittest.skipUnless(core.DB.exists(), "Build the KJV study index first")
class TestBibleReferences(unittest.TestCase):
    def test_whole_book_chapter_and_verse_range(self):
        self.assertEqual(store.ref_info("Genesis"), (1, 0, 0, 0, "Genesis"))
        self.assertEqual(store.ref_info("Romans 4"), (45, 4, 1, 999, "Romans 4"))
        self.assertEqual(store.ref_info("First John 5:11–13"), (62, 5, 11, 13, "1 John 5:11-13"))
        self.assertEqual(store.ref_info("Psalm 119:176")[4], "Psalms 119:176")
        self.assertEqual(store.ref_info("1 Cor. 15:58")[4], "1 Corinthians 15:58")

    def test_out_of_bounds_and_malformed_references(self):
        for ref in (
            "",
            "NoSuchBook 1",
            "Romans 0",
            "John 22",
            "Psalm 119:177",
            "Jude 1:26",
            "John 3:0",
            "John 3:999",
            "John 3:15-999",
            "John 3:18-16",
            "John 3:16-4:5",
            "John -3:16",
            "John 3:16,17",
        ):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                store.ref_info(ref)

    def test_valid_aliases_collapse_in_source_order(self):
        doc = document(
            item(references=["1 John 5:7", "Romans 4", "First John 5:7"]),
            item(references=["1 John 5:99"]),
        )
        valid, issues = store.validate(doc, ROW, 0, 120, CUES)
        self.assertEqual(valid[0][3]["references"], ["1 John 5:7", "Romans 4"])
        self.assertEqual([x[0] for x in issues], [1])
        self.assertEqual(len(doc["arguments"][0]["references"]), 3)

    def test_kjv_context_merges_overlaps(self):
        text = run.kjv_context(document(item(references=["John 3:16-17", "John 3:17"])))
        self.assertEqual(text.count("John 3:17 "), 1)
        self.assertIn("John 3:16 For God so loved the world", text)
        self.assertNotIn("INCOMPLETE", text)

    def test_omitted_context_is_flagged(self):
        for refs in (
            ["Genesis"],
            ["Psalms 119:1-176"],
            ["John 3:999"],
            [
                "Psalms 119:1-176",
                "Romans 8:1-39",
                "Genesis 1:1-31",
                "Matthew 5:1-48",
                "Matthew 6:1-34",
                "Luke 1:1-80",
            ],
        ):
            with self.subTest(refs=refs):
                text = run.kjv_context(document(item(references=refs)))
                if refs == ["Psalms 119:1-176"] and "Psalms 119:176 " in text:
                    continue
                self.assertTrue("INCOMPLETE" in text, "KJV excerpt omits context without notice")


class TestAtomicImport(unittest.TestCase):
    def setUp(self):
        # Real SQLite tables and triggers, isolated in memory. All source reads are synthetic.
        with patch.object(store, "DB", ":memory:"), patch.object(store, "DIR", Mock()):
            c = store.db(writer=True)
        self.addCleanup(c.close)
        step = store.STEP
        with c:
            c.execute(
                """INSERT INTO sources(id,title,preacher,duration,availability,flags,kind)
                         VALUES(?,?,?,?,'available','[]','recording')""",
                (SID, ROW["title"], ROW["preacher"], 2 * step),
            )
            c.executemany(
                "INSERT INTO jobs(sid,lo,hi) VALUES(?,?,?)", [(SID, 0, step), (SID, step, 2 * step)]
            )
        self.c = c
        second = item(
            start=core.clock(step + 10),
            end=core.clock(step + 14),
            anchor="The second section begins here",
        )
        self.fake = document(item(), second)
        self.lines = CUES + [(step + 10, step + 14, second["anchor"])]

    def _import(self):
        with (
            patch.object(store, "read_caption", return_value=self.lines),
            patch.object(store, "Path") as path,
            patch("builtins.print"),
        ):
            path.return_value.read_text.return_value = json.dumps(self.fake)
            store.import_full(self.c, "synthetic.json")

    def _source(self, title):
        return dict(
            ROW,
            title=title,
            duration=2 * store.STEP,
            digest="abc",
            stamp=123,
            url="test",
            vtt_url="test.vtt",
            excluded=False,
            issue=None,
            local=True,
            duplicate_of=None,
        )

    def _plan(self, title, label):
        with (
            patch.object(store, "connect") as connect,
            patch.object(store, "read_labels", return_value=[dict(ROW, title=label)]),
        ):
            connect.return_value.execute.return_value.fetchall.return_value = [self._source(title)]
            return store.plan(self.c)

    def test_worker_rechecks_planned_cue_times_before_read_and_save(self):
        title = ROW["title"]
        self._plan(title, title)
        current = self._source(title)
        with (
            patch.object(run, "RESERVE") as reserve,
            patch.object(run, "connect") as connect,
            patch.object(run, "caption_path") as path,
            patch.object(run, "read_caption", return_value=self.lines),
            patch.object(model, "extract", return_value=(document(item()), {})) as extract,
        ):
            reserve.exists.return_value = False
            row = run.choose(self.c, [], False, 0)
            connect.return_value.execute.return_value.fetchone.return_value = current
            path.return_value.stat.return_value.st_mtime_ns = current["stamp"]
            outcome = run.run_one(row)
            # The words and duration are unchanged. The caption and study index
            # now agree with each other, but no longer with the planned revision.
            current["stamp"] += 1
            path.return_value.stat.return_value.st_mtime_ns = current["stamp"]
            with self.assertRaises(model.WorkerError) as error:
                run.run_one(row)
            self.assertEqual(error.exception.status, "paused")
            extract.assert_called_once()
            with self.assertRaises(model.WorkerError):
                run.record(self.c, row, outcome)
        self.assertEqual(run.snapshot(self.c), {"queued": 2})
        self.assertIsNone(self.c.execute("SELECT 1 FROM results").fetchone())

    def test_study_priority_matches_whole_recording_ids_with_or_without_markup(self):
        with tempfile.TemporaryDirectory() as root, patch.object(store, "ROOT", Path(root)):
            studies = Path(root) / "doctrine"
            studies.mkdir()
            for citation, priority in [(f"recording {SID}.", 1), (f"`{SID}`", 1), (SID + "0", 2)]:
                with self.subTest(citation=citation):
                    (studies / "test.md").write_text(citation)
                    self._plan(ROW["title"], ROW["title"])
                    self.assertEqual(
                        self.c.execute("SELECT priority FROM sources").fetchone()[0], priority
                    )

    def test_revision_retires_old_results_and_refreshes_jobs(self):
        title = ROW["title"]
        self._plan(title, title)
        self._import()
        self.assertEqual(self._plan(title, title), 0)
        self.assertEqual(run.snapshot(self.c), {"extracted": 2})
        with self.assertRaises(ValueError):
            self._plan(title, "Corrected title")
        self.assertEqual(run.snapshot(self.c), {"extracted": 2})
        old = self.c.execute("SELECT revision FROM sources").fetchone()[0]
        self.assertEqual(self._plan("Corrected title", "Corrected title"), 2)
        self.assertEqual(run.snapshot(self.c), {"queued": 2})
        retired = self.c.execute("SELECT revision, results FROM retired").fetchone()
        self.assertEqual(retired["revision"], old)
        self.assertEqual(len(json.loads(retired["results"])), 2)
        for table in ("arguments", "results"):
            self.assertEqual(self.c.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        self.assertEqual(
            self.c.execute("SELECT count(*) FROM search WHERE search MATCH 'context'").fetchone()[
                0
            ],
            0,
        )

    def test_successful_import_assigns_each_claim_to_one_job(self):
        self._import()
        self.assertEqual(run.snapshot(self.c), {"extracted": 2})
        claims = list(map(tuple, self.c.execute("SELECT lo,start FROM arguments ORDER BY lo")))
        self.assertEqual(claims, [(0, 10), (store.STEP, store.STEP + 10)])
        results = self.c.execute("SELECT lo,payload FROM results WHERE phase='reader' ORDER BY lo")
        docs = [json.loads(row[1]) for row in results]
        self.assertEqual(len(docs), 2)
        self.assertTrue(all(x["id"] == SID and len(x["arguments"]) == 1 for x in docs))

    def _check(self):
        # The integrity checker opens and closes its own read snapshot.
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        self.c.backup(db)
        with (
            patch.object(quality, "db", return_value=db),
            patch.object(quality, "read_caption", return_value=self.lines),
            patch("builtins.print"),
        ):
            quality.check()

    def test_review_retry_keeps_active_evidence_and_clears_resolved_findings(self):
        self._import()
        held = dict(
            document(item(claim="Corrected during review.")),
            audit={"uncertain": True, "label_findings": [{"field": "preacher"}]},
        )
        store.store_result(self.c, SID, 0, "review", held, {}, self.lines, hold=True)
        run.retry(self.c, [SID])
        self.assertEqual(run.snapshot(self.c), {"extracted": 2})
        self.assertIsNotNone(self.c.execute("SELECT 1 FROM label_findings").fetchone())
        self._check()
        clean = dict(document(item()), audit={"uncertain": False})
        store.store_result(self.c, SID, 0, "review", clean, {}, self.lines)
        self.assertIsNone(self.c.execute("SELECT 1 FROM label_findings").fetchone())
        self.assertEqual(run.snapshot(self.c), {"done": 1, "extracted": 1})

    def test_unresolved_reviews_cannot_be_marked_checked(self):
        self._import()
        for audit in (
            {"uncertain": True},
            {"uncertain": False, "label_findings": [{"field": "preacher"}]},
        ):
            with self.subTest(audit=audit):
                data = dict(document(item()), audit=audit)
                store.store_result(self.c, SID, 0, "review", data, {}, self.lines)
                self.assertEqual(run.snapshot(self.c), {"held": 1, "extracted": 1})
                record = self.c.execute("SELECT status FROM arguments WHERE lo=0").fetchone()
                self.assertEqual(record[0], "needs review")
                self._check()
                with self.c:
                    self.c.execute("UPDATE jobs SET stage='done' WHERE lo=0")
                    self.c.execute("UPDATE arguments SET status='checked' WHERE lo=0")
                with self.assertRaisesRegex(ValueError, "without a clean review"):
                    self._check()

    def test_invalid_review_does_not_replace_a_draft(self):
        self._import()
        for audit in (None, {}, {"uncertain": 0}, {"uncertain": False, "label_findings": "none"}):
            with self.subTest(audit=audit), self.assertRaises(ValueError):
                store.store_result(
                    self.c, SID, 0, "review", dict(document(), audit=audit), {}, self.lines
                )
        self.assertEqual(run.snapshot(self.c), {"extracted": 2})
        self.assertEqual(self.c.execute("SELECT count(*) FROM arguments").fetchone()[0], 2)

    def test_review_requires_a_first_reading(self):
        reviewed = dict(document(item()), audit={"uncertain": False})
        with self.assertRaisesRegex(ValueError, "reader payload"):
            store.store_result(self.c, SID, 0, "review", reviewed, {}, self.lines)
        self.assertEqual(run.snapshot(self.c), {"queued": 2})

    def test_retry_cannot_relabel_an_unresolved_review_as_a_draft(self):
        self._import()
        held = dict(document(item()), audit={"uncertain": True})
        store.store_result(self.c, SID, 0, "review", held, {}, self.lines, hold=True)
        run.retry(self.c, [SID])
        with self.c:
            self.c.execute("UPDATE arguments SET status='draft' WHERE lo=0")
        with self.assertRaisesRegex(ValueError, "Status mismatch"):
            self._check()

    def test_empty_section_missing_its_reader_payload_fails_integrity_check(self):
        self.fake = document()
        self._import()
        self._check()
        with self.c:
            self.c.execute("DELETE FROM results WHERE lo=0")
        with self.assertRaisesRegex(ValueError, SID):
            self._check()

    def test_late_write_failure_preserves_every_original_job(self):
        c = self.c
        c.execute("""CREATE TRIGGER test_late_error BEFORE INSERT ON results
                     WHEN NEW.lo > 0 BEGIN SELECT RAISE(FAIL,'test late write failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "test late write failure"):
            self._import()
        self.assertEqual(run.snapshot(c), {"queued": 2})
        for table in ("arguments", "results", "events"):
            self.assertEqual(c.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)
        self.assertEqual(
            c.execute("SELECT count(*) FROM search WHERE search MATCH 'context'").fetchone()[0], 0
        )


class TestCoverage(unittest.TestCase):
    def test_section_partition_including_short_tails(self):
        s = store.STEP
        for duration in (0, 1, 149, 150, s - 1, s, s + 1, s + 149, s + 150, 2 * s, 4 * s + 149):
            with self.subTest(duration=duration):
                pieces = store.sections(duration)
                self.assertEqual(sum(hi - lo for lo, hi in pieces), duration)
                self.assertTrue(all(0 <= lo < hi <= duration for lo, hi in pieces))
                self.assertEqual([p[1] for p in pieces[:-1]], [p[0] for p in pieces[1:]])
                if duration:
                    self.assertEqual((pieces[0][0], pieces[-1][1]), (0, duration))
        self.assertEqual(store.sections(s + 149), [(0, s + 149)])
        self.assertEqual(store.sections(s + 150), [(0, s), (s, s + 150)])

    @unittest.skipUnless(
        core.DB.exists() and store.DB.exists(), "Build and plan the live queue first"
    )
    def test_live_jobs_cover_exactly_the_available_primary_recordings(self):
        # The worker may finish jobs while tests run. Pin one read snapshot and avoid static totals.
        with closing(core.connect()) as src, closing(store.db()) as queue:
            src.execute("BEGIN")
            queue.execute("BEGIN")
            index = {x["id"]: x for x in src.execute("SELECT * FROM sermons")}
            sources = {x["id"]: x for x in queue.execute("SELECT * FROM sources")}
            labels = {x["id"]: x for x in audit.read_labels()}
            jobs = defaultdict(list)
            for x in queue.execute("SELECT sid,lo,hi FROM jobs ORDER BY sid,lo"):
                jobs[x["sid"]].append((x["lo"], x["hi"]))
            self.assertEqual(set(sources), set(index))
            self.assertEqual(set(sources), set(labels))
            self.assertFalse(set(jobs) - set(sources))
            for sid, row in index.items():
                source = sources[sid]
                for field in ("digest", "title", "preacher", "duration", "url", "vtt_url"):
                    self.assertEqual(source[field], row[field], (sid, field))
                self.assertEqual(source["alias"], row["duplicate_of"], sid)
                self.assertEqual(json.loads(source["flags"]), labels[sid]["flags"], sid)
                self.assertEqual(source["kind"], labels[sid]["kind"], sid)
                primary = bool(
                    row["local"]
                    and row["vtt_url"]
                    and not row["issue"]
                    and not row["excluded"]
                    and not row["duplicate_of"]
                )
                self.assertEqual(source["availability"] == "available", primary, sid)
                expected = store.sections(row["duration"]) if primary else []
                self.assertEqual(jobs.get(sid, []), expected, sid)
            for table in ("arguments", "results"):
                orphan = queue.execute(f"""SELECT x.sid FROM {table} x LEFT JOIN jobs j
                        ON j.sid=x.sid AND j.lo=x.lo WHERE j.sid IS NULL LIMIT 1""").fetchone()
                self.assertIsNone(orphan, table)
            unreviewed = queue.execute("""SELECT j.sid FROM jobs j WHERE j.stage='done'
                AND NOT EXISTS (SELECT 1 FROM results r WHERE r.sid=j.sid AND r.lo=j.lo
                                AND r.phase='review') LIMIT 1""").fetchone()
            self.assertIsNone(unreviewed)


if __name__ == "__main__":
    unittest.main()
