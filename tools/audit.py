"""Look up evidence for a label or follow a sermon's Scripture references."""

from __future__ import annotations

import json

from tools.core import LIB, catalog, clock, norm


def read_labels(review=False):
    path = LIB / ("review.jsonl" if review else "labels.jsonl")
    if not path.exists():
        return []
    with path.open() as f:
        for line in f:
            yield json.loads(line)


def review(c, a):
    n = 0
    for x in read_labels(True):
        if a.query and norm(a.query) not in norm(str(x)):
            continue
        print(x["id"], x["preacher"], "·", x["title"], "—", ", ".join(x["flags"]))
        n += 1
        if n >= a.limit:
            break
    return n


def label(sid):
    row = next((x for x in read_labels() if x["id"] == sid), None)
    r = next((x for x in catalog() if x["id"] == sid), None)
    print(json.dumps({"project": row, "archive": r}, ensure_ascii=False, indent=2))
    return 1


def outline(c, s):
    if not s["local"]:
        raise ValueError("This recording has no usable transcript.")
    sid = s["duplicate_of"] or s["id"]
    names = dict(c.execute("SELECT DISTINCT book_id,book FROM verses"))
    passages = {}
    for start, book, ch, v, kind in c.execute(
        """SELECT p.start,r.book_id,r.chapter,r.verse,r.kind FROM refs r
         JOIN passages p ON p.id=r.passage WHERE p.sermon=? ORDER BY p.start,r.book_id,r.chapter,r.verse""",
        (sid,),
    ):
        ref = names[book] + " " + str(ch) + (":" + str(v) if v else "")
        if kind == "wording":
            ref += "*"
        passages.setdefault(start, []).append(ref)
    print(s["preacher"], "·", s["title"])
    print("Approximate sections. An asterisk marks a KJV wording match. Verify in context.")
    for start, refs in passages.items():
        print(clock(start), "  " + ", ".join(refs))
    return len(passages)


def reviewed(c, b, ch, lo, hi, where, params):
    import csv

    from tools.core import (
        ROOT,
        book_names,
        caption_path,
        parse_ref,
        read_caption,
        timecode,
    )

    books = book_names(c.execute("SELECT DISTINCT book_id,book FROM verses"))
    with (ROOT / "curation" / "links.tsv").open() as f:
        for x in csv.DictReader(f, delimiter="\t"):
            book, chapter, l, h = parse_ref(x["reference"], books)
            if book != b or chapter != ch or l > hi or h < lo:
                continue
            r = c.execute(
                "SELECT * FROM sermons s WHERE s.id=? AND s.local=1 AND s.excluded IS NULL" + where,
                (x["id"], *params),
            ).fetchone()
            if r is None:
                continue
            t = timecode(x["at"])
            excerpt = " ".join(
                body for a, u, body in read_caption(caption_path(x["id"])) if a < t + 24 and u > t
            )
            yield dict(
                dict(r),
                start=t,
                sample=excerpt[:300],
                evidence="reviewed study · doctrine/" + x["study"] + ".md",
            )


def write_review(c):
    """Emit the unresolved labels, with the original ID and how far checking got."""
    from tools.core import ROOT

    records = {r["id"]: r for r in c.execute("SELECT id,vtt_url,url,issue,local FROM sermons")}
    problems = list(read_labels(True))
    groups = [
        ("competing site records", "Conflicting archive entries"),
        ("speaker unconfirmed", "Unconfirmed speakers"),
        ("possible partial transcript", "Possible gaps in the captions"),
    ]
    text = [
        "# Recordings for review",
        "",
        "An entry can have more than one flag. Each recording appears once, with its stable ID. A title can be established while the original website listings still conflict. A sparse transcript may cover only part of a service.",
        "",
        "A name in a folder can identify the host. Check the speaker and the portion being cited. Use `python3 bible.py label ID` to see the archive records or `python3 bible.py context ID 20:00` to read around a timestamp.",
        "",
        "See the [reviewed recordings](DECISIONS.md) and [coverage report](../COVERAGE.md).",
        "",
    ]
    remaining = {r["id"]: r for r in problems}
    for flag, title in groups + [(None, "Other items")]:
        rows = [r for r in remaining.values() if not flag or flag in r["flags"]]
        if not rows:
            continue
        text.extend(
            [
                "## " + title,
                "",
                "| Recording | Current label | Check needed | Text |",
                "|---|---|---|---|",
            ]
        )
        for r in sorted(rows, key=lambda x: (x["preacher"], x["title"])):
            i = r["id"]
            source = records[i]
            name = (
                (r["preacher"] + " · " + r["title"])
                .replace("|", "·")
                .replace("[", "(")
                .replace("]", ")")
            )
            link = source["vtt_url"] or source["url"]
            evidence = (
                "Captions"
                if source["local"]
                else ("Withheld" if source["issue"] else "No captions")
            )
            if link:
                evidence = "[" + evidence + "](" + link + ")"
            text.append(
                "| `" + i + "` | " + name + " | " + ", ".join(r["flags"]) + " | " + evidence + " |"
            )
            del remaining[i]
        text.append("")
    (ROOT / "curation" / "REVIEW.md").write_text("\n".join(text).rstrip() + "\n")
