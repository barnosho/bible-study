"""Audit support shared by the queue and the offline integrity check."""

from __future__ import annotations

import json
from collections import Counter
from contextlib import closing

from tools.claims.mining import scan_cues
from tools.claims.store import db, review_requires_hold, tokens, validate
from tools.core import caption_path, clock, read_caption


def check_leads(row, valid, lines):
    """Point the reviewer at explicit reasoning that the reader did not cover."""
    # The optional lead index can be absent or stale. Its digest covers words,
    # not cue times, so even a matching digest cannot establish section ownership.
    *_, hits = scan_cues(row["id"], lines)
    return [
        [clock(t), tag]
        for _, _, t, _, tag, *_ in hits
        if row["lo"] <= t < row["hi"]
        and not any(start - 2 <= t <= end + 2 for start, end, *_ in valid)
    ]


def near_edges(c, sid, lo, hi):
    return [
        dict(r)
        for r in c.execute(
            """SELECT start,stop,kind,claim FROM arguments
              WHERE sid=? AND lo<>? AND stop>=? AND start<? ORDER BY start""",
            (sid, lo, lo - 100, hi + 100),
        )
    ]


def collisions(c, sid, lo, hi, valid):
    """An identical anchored claim at a boundary needs review. Repetitions elsewhere are valid."""
    existing = [
        dict(r)
        for r in c.execute(
            """SELECT start,stop,kind,claim,anchor FROM arguments
        WHERE sid=? AND lo<>? AND stop>=? AND start<?""",
            (sid, lo, lo - 100, hi + 100),
        )
    ]
    seen = []
    for i, (a, b, _, x) in enumerate(valid):
        key = tokens(x["claim"])
        if any(
            a < z["stop"]
            and b > z["start"]
            and key == tokens(z["claim"])
            and x["kind"] == z["kind"]
            for z in existing
        ):
            seen.append([i, "Repeated overlapping claim"])
        existing.append({"start": a, "stop": b, "kind": x["kind"], "claim": x["claim"]})
    return seen


def check():
    """Verify every indexed row against the retained payload, cues and reference rules."""
    with closing(db()) as c:
        c.execute("BEGIN")
        counts = Counter()
        if c.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Database integrity error")
        missing = c.execute(
            """SELECT j.sid,j.lo FROM jobs j WHERE j.stage IN ('indexed','done','extracted')
               AND (NOT EXISTS (SELECT 1 FROM results r WHERE r.sid=j.sid AND r.lo=j.lo
                                AND r.phase='reader')
                    OR (j.stage='done' AND NOT EXISTS (SELECT 1 FROM results r
                        WHERE r.sid=j.sid AND r.lo=j.lo AND r.phase='review'))) LIMIT 1"""
        ).fetchone()
        if missing:
            raise ValueError(f"Missing index payload for {missing['sid']} at {missing['lo']}")
        # A retry returns a held job to 'extracted'. Its last review remains
        # the active evidence until a new review replaces it atomically.
        sql = """SELECT j.sid,j.lo,j.hi,j.stage,r.phase,r.payload FROM jobs j JOIN results r ON
            r.sid=j.sid AND r.lo=j.lo AND r.phase=CASE WHEN j.stage IN ('done','held','extracted')
            AND EXISTS (SELECT 1 FROM results v WHERE v.sid=j.sid AND v.lo=j.lo AND v.phase='review')
            THEN 'review' ELSE 'reader' END WHERE j.stage<>'gap' ORDER BY j.sid,j.lo"""
        last = None
        for r in c.execute(sql):
            if last != r["sid"]:
                last = r["sid"]
                src = c.execute("SELECT * FROM sources WHERE id=?", (last,)).fetchone()
                lines = read_caption(caption_path(last))
                counts["recordings"] += 1
            doc = json.loads(r["payload"])
            valid, issues = validate(doc, src, r["lo"], r["hi"], lines)
            saved = c.execute(
                "SELECT * FROM arguments WHERE sid=? AND lo=? ORDER BY id", (last, r["lo"])
            ).fetchall()
            counts["segments"] += 1
            counts["excluded entries"] += len(issues)
            if r["stage"] == "done" and (
                issues or r["phase"] != "review" or review_requires_hold(doc.get("audit"))
            ):
                raise ValueError(f"{last} at {r['lo']} marked checked without a clean review")
            if r["stage"] == "indexed" and (issues or r["phase"] != "reader"):
                raise ValueError(f"{last} at {r['lo']} marked indexed without clean evidence")
            if len(saved) != len(valid):
                raise ValueError(f"Incorrect row count for {last} at {r['lo']}")
            if r["stage"] == "done":
                statuses = ("checked",)
            elif r["stage"] == "indexed":
                statuses = ("anchored",)
            elif r["stage"] == "held" or r["phase"] == "review" or issues:
                statuses = ("needs review",)
            else:
                # A failed review attempt can leave only the original reading.
                statuses = ("draft", "needs review")
            for (a, b, m, x), record in zip(valid, saved):
                if record["status"] not in statuses:
                    raise ValueError(f"Status mismatch on {last} at {a}")
                if (
                    a != record["start"]
                    or b != record["stop"]
                    or m != record["marker"]
                    or x["references"] != json.loads(record["refs"])
                ):
                    raise ValueError(f"Evidence mismatch on {last} at {a}")
                if any(
                    record[k] != v for k, v in x.items() if k not in ("start", "end", "references")
                ):
                    raise ValueError(f"Payload mismatch on {last} at {a}")
                counts[record["status"]] += 1
        if (
            sum(counts[k] for k in ("draft", "anchored", "checked", "needs review"))
            != c.execute("SELECT count(*) FROM arguments").fetchone()[0]
        ):
            raise ValueError("A claim has no corresponding payload.")
        print("Current argument index passed", dict(counts))


if __name__ == "__main__":
    check()
