"""Generate reproducible study leads. These labels never assert anyone's position."""

from __future__ import annotations

import collections
import csv
import json
import re

from tools.core import LIB, ROOT, book_names, clock, connect, norm, parse_ref

SOURCE = ROOT / "curation" / "topics.tsv"
MAP = LIB / "topics.json"


def topics():
    with SOURCE.open(encoding="utf-8", newline="") as f:
        for x in csv.DictReader(f, delimiter="\t"):
            x["terms"] = x["terms"].split("|")
            x["passages"] = x["passages"].split("|")
            yield x


def expand(q):
    text = " " + re.sub("[^a-z0-9]+", " ", q.lower()) + " "
    related = []
    for t in topics():
        if any(
            " " + re.sub("[^a-z0-9]+", " ", s.lower()) + " " in text
            for s in t["terms"] + [t["topic"]]
        ):
            related.extend(t["terms"] + [t["topic"]])
    return list(dict.fromkeys(related))


def generate():
    c = connect()
    c.execute("BEGIN")
    labels = {
        x["id"]: x
        for x in c.execute("""SELECT id,title,preacher,duration,folder,url,vtt_url FROM sermons
       WHERE local=1 AND excluded IS NULL AND duplicate_of IS NULL""")
    }
    if not labels:
        c.close()
        print("No usable transcripts. Keeping the previous topic map and coverage reports.")
        return
    books = book_names(c.execute("SELECT DISTINCT book_id,book FROM verses"))
    data = {}
    for t in topics():
        q = " OR ".join(
            '"' + re.sub(r"[^a-z0-9]+", " ", s.lower()).strip() + '"' for s in t["terms"]
        )
        hits = {}
        anchors = collections.Counter()
        for ref in t["passages"]:
            b, ch, v, u = parse_ref(ref, books)
            if not c.execute(
                "SELECT 1 FROM verses WHERE book_id=? AND chapter=? AND verse=?", (b, ch, u)
            ).fetchone():
                raise ValueError(f"Bad reference {ref}")
            for row in c.execute(
                """SELECT DISTINCT p.sermon FROM refs r JOIN passages p ON p.id=r.passage
                WHERE r.book_id=? AND r.chapter=? AND r.verse BETWEEN ? AND ?""",
                (b, ch, v, u),
            ):
                anchors[row[0]] += 1
        for sid, start in c.execute(
            """SELECT p.sermon,p.start FROM spoken JOIN passages p ON p.id=spoken.rowid
             WHERE spoken MATCH ?""",
            (q,),
        ):
            if sid not in labels:
                continue
            hits.setdefault(sid, []).append(start)
        matches = []
        keys = [norm(t) for t in t["terms"]]
        for sid, times in hits.items():
            n = len(times)
            k = anchors[sid]
            title = norm(labels[sid]["title"])
            named = any(key in title for key in keys)
            if not named and n < 3 and not k:
                continue
            score = (15 if named else 0) + min(15, n) + 6 * k
            matches.append([sid, score, times[0], n, k])
        data[t["topic"]] = dict(t, matches=sorted(matches, key=lambda x: (-x[1], x[0])))
    tmp = MAP.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n")
    tmp.replace(MAP)
    report(c, labels, data)
    print(f"Mapped {len(data)} topics across {len(labels):,} distinct usable transcripts.")
    c.close()


def report(c, labels, data):
    from tools.audit import write_review

    if (LIB / "review.jsonl").is_file():
        write_review(c)

    def one(sql):
        return c.execute(sql).fetchone()[0]

    grouped = list(
        c.execute("""SELECT preacher,count(*),sum(local),sum(duplicate_of IS NOT NULL),sum(vtt_url IS NULL),
            sum(issue IS NOT NULL) FROM sermons WHERE excluded IS NULL GROUP BY preacher ORDER BY sum(local) DESC,preacher""")
    )
    rows = [
        "# Library coverage",
        "",
        "This is a snapshot of the local preaching and salvation collections. A recording may be a sermon, a clip, a conference session or another resource. The live catalog is searchable with `python3 bible.py titles`.",
        "",
        "| Measure | Count |",
        "|---|---:|",
    ]
    for label, sql in [
        ("Catalog entries", "SELECT count(*) FROM sermons"),
        ("Entries without a caption link", "SELECT count(*) FROM sermons WHERE vtt_url IS NULL"),
        (
            "Excluded caption links",
            "SELECT count(*) FROM sermons WHERE vtt_url IS NOT NULL AND excluded IS NOT NULL",
        ),
        ("Usable caption files", "SELECT count(*) FROM sermons WHERE excluded IS NULL AND local=1"),
        (
            "Repeated copies",
            "SELECT count(*) FROM sermons WHERE excluded IS NULL AND duplicate_of IS NOT NULL",
        ),
        (
            "Distinct searchable texts",
            "SELECT count(*) FROM sermons WHERE excluded IS NULL AND local=1 AND duplicate_of IS NULL",
        ),
        (
            "Captions withheld after quality checks",
            "SELECT count(*) FROM sermons WHERE excluded IS NULL AND issue IS NOT NULL",
        ),
        (
            "Caption links still missing locally",
            "SELECT count(*) FROM sermons WHERE local=0 AND excluded IS NULL AND issue IS NULL AND vtt_url IS NOT NULL",
        ),
        (
            "Searchable passages",
            "SELECT count(*) FROM passages p JOIN sermons s ON s.id=p.sermon WHERE s.local=1 AND s.excluded IS NULL",
        ),
        (
            "Potential verse and chapter links",
            "SELECT count(*) FROM refs r JOIN passages p ON p.id=r.passage JOIN sermons s ON s.id=p.sermon WHERE s.local=1 AND s.excluded IS NULL",
        ),
    ]:
        rows.append(f"| {label} | {one(sql):,} |")
    if (LIB / "label-stats.json").exists():
        stats = json.loads((LIB / "label-stats.json").read_text())
        rows += [
            "",
            f"Automated checks examined {stats['checked openings']:,} openings. The [recording review](curation/DECISIONS.md) contains {stats.get('reviewed correction', 0):,} content decisions. {stats['review entries']:,} records still carry a [review flag](curation/REVIEW.md), including unconfirmed speakers. Use `python3 bible.py review` to see them. See [how labels work](curation/README.md).",
        ]
        rows += [
            "",
            f"Of the records flagged for review, {stats.get('speaker unconfirmed', 0):,} have no confirmed speaker and {stats.get('possible partial transcript', 0):,} may have only partial text. The counts can overlap. Searchable text can include introductions and incomplete services. Inspect each passage before citing it.",
        ]
    inventory = LIB / "inventory.json"
    if inventory.exists():
        info = json.loads(inventory.read_text())
        rows += [
            "",
            "## Archive snapshot",
            "",
            f"Directory scan on {info.get('scanned', '')[:10]} UTC. The importer visited {info.get('folders_seen', 0):,} folders. {len(info.get('failed_listings', {}))} listings failed. The site and archive supplied {info.get('with_site_labels', 0):,} matches with website labels. Original filenames remain available when a website label is missing.",
        ]
        if info.get("capped_folders"):
            rows += [
                "",
                "One or more directory listings reached the host’s size limit. Website metadata supplied additional links. The counts cover the entries found. They do not prove the archive is exhaustive.",
            ]
        meta = info.get("metadata", {})
        for pg in meta.get("failed_pages", []):
            part = next((x for x in meta.get("partial_pages", []) if x["page"] == pg), None)
            if part:
                rows += [
                    "",
                    f"The website returned an error for metadata page {pg}. A smaller request recovered {part['rows_recovered']} of its {part['limit']} entries. Some of the remaining entries may already be in the directory listings.",
                ]
            else:
                rows += ["", f"Website metadata page {pg} was unavailable."]
    rows += [
        "",
        "## Sources",
        "",
        "Counts include copies and omit excluded files. Different speakers may appear in the same folder. A label alone cannot settle who is speaking.",
        "",
        "| Index label | Searchable | Catalog | No captions | Quality issues |",
        "|---|---:|---:|---:|---:|",
    ]
    for who, n, k, dups, m, bad in grouped:
        rows.append("| " + who.replace("|", "·") + f" | {k:,} | {n:,} | {m:,} | {bad:,} |")
    (ROOT / "COVERAGE.md").write_text("\n".join(rows) + "\n")
    rows = [
        "# Doctrinal concordance",
        "",
        "These are starting points for study. The linked studies contain reasoned arguments. The other rows are search leads drawn from Scripture and transcript wording.",
        "",
        "A recording appears when the transcript matches a topic in at least three passages, or a spoken match has support from a title or a listed Scripture reference. A match can be an objection. Check the surrounding words before attributing a view. Counts overlap across subjects.",
        "",
        'Use `python3 bible.py topics "eternal security"` for starting points with timestamps.',
        "",
        "| Subject | Passages to compare | Candidate recordings |",
        "|---|---|---:|",
    ]
    for name, t in data.items():
        cell = "[" + name + "](doctrine/" + t["study"] + ".md)" if t["study"] else name
        rows.append(
            "| "
            + cell
            + " | "
            + ", ".join(t["passages"]).replace("-", "–")
            + f" | {len(t['matches']):,} |"
        )
    (ROOT / "TOPICS.md").write_text("\n".join(rows) + "\n")


def show(q):
    if not MAP.is_file():
        raise ValueError("Run python3 bible.py map first.")
    data = json.loads(MAP.read_text())
    c = connect()
    found = 0
    for name, t in data.items():
        if q and not any(norm(q) in norm(term) for term in [name] + t["terms"] + t["passages"]):
            continue
        found += 1
        print(f"{name}  ·  {len(t['matches'])} candidate recordings")
        if not q:
            continue
        if t["study"]:
            print("  Read doctrine/" + t["study"] + ".md")
        print("  " + ", ".join(t["passages"]))
        seen = set()
        for sid, _, start, n, k in t["matches"]:
            row = c.execute(
                "SELECT * FROM sermons WHERE id=? AND local=1 AND excluded IS NULL", (sid,)
            ).fetchone()
            if not row or row["preacher"] in seen or row["duration"] < 1200:
                continue
            print(
                f"  {sid} @ {clock(start)}  {row['preacher']} · {row['title']}  ({n} matching sections, {k} passage links)"
            )
            seen.add(row["preacher"])
            if len(seen) >= 5:
                break
    if not found:
        print("No mapped subject. Search the full sermons with python3 bible.py search instead.")
    c.close()
