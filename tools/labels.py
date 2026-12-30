"""Reconcile raw labels, transcript evidence and reversible project corrections."""

from __future__ import annotations

import gzip
import html
import json
import re
import unicodedata
from collections import Counter
from contextlib import closing

from tools.core import (
    LIB,
    ROOT,
    caption_path,
    catalog,
    clock,
    connect,
    cues,
    norm,
    read_caption,
    timecode,
)

OVERRIDES = ROOT / "curation" / "overrides.json"
AUDIT = LIB / "labels.jsonl"
PENDING = LIB / "review.jsonl"
# Stable search names omit offices, which can vary across dates. Source wording is retained.
NAMES = {
    "Steven Anderson": ("steven l anderson", "steven l. anderson", "anderson", "steve anderson"),
    "Bruce Mejia": ("mejia", "bruce mejía", "bruce mejia jr"),
    "Dillon Awes": ("awes", "dylan awes"),
    "Jonathan Shelley": ("shelley", "jonathan shelley jr"),
    "Aaron Thompson": ("pastor thompson",),
    "Remy Thompson": ("remy thompson",),
    "Corbin Ressl": ("ressl",),
    "Matthew Stucky": ("matt stucky", "stucky"),
    "Enrique Reyes": ("reyes",),
    "Jared Pozarnsky": ("pozarnsky",),
    "Roger Jimenez": ("jimenez", "roger jiménez"),
    "Ben Naim": ("naim", "benjamin naim"),
    "Chris Segura": ("segura", "christopher segura"),
    "Raymond Cooper": ("cooper",),
    "Jesus Cardona": ("cardona",),
    "David Berzins": ("berzins", "david bertzins"),
    "Alexander Larson": ("alex larson",),
    "James Cobb": ("j cobb",),
    "Philip Milstead": ("phil milstead",),
    "Alberto Hernandez": ("alberto hernández",),
    "Jorge Villarreal": ("jorge villareal",),
    "Diego Orozco": ("diego hernández orozco",),
}


def plain(s):
    return " ".join(
        re.findall(
            r"[a-z0-9]+",
            unicodedata.normalize("NFKD", s.lower()).encode("ascii", "ignore").decode(),
        )
    )


ALIASES = {plain(x): k for k, v in NAMES.items() for x in (k, *v)}
ROLE = re.compile(r"^(?:brother|bro|pastor|evangelist|deacon|hermano|hno)\.?\s+", re.I)


def clean(v):
    return " ".join(html.unescape(v or "").replace("_", " ").replace("\u200b", "").split()).strip(
        "| "
    )


def name(raw):
    s = clean(raw)
    s = re.sub(r"\bS[FC][BC]C? *(Spokane|Vancouver|Indianapolis)\b", r"SFBC \1", s, flags=re.I)
    if s in ("Remy Bro", "Remy Brother", "Andrew Brother"):
        return s.split()[0]
    if s in ("Hermano Andreoli", "Hno. Andreoli"):
        return "Andreoli"
    if s in ("Pastor Bougardt", "Oscar Peter Bougardt"):
        return "Oscar Peter Bougardt"
    s = re.sub(r"^Sermons? +", "", s, flags=re.I)
    if "|" in s:
        who, where = map(str.strip, s.split("|", 1))
        if len(ROLE.sub("", who).split()) > 1 or name(who) in NAMES:
            return name(who)
        s = ROLE.sub("", who) + " | " + where if not who.startswith("Pastor ") else who
    if s in ("Pastor Taverner", "Ian Taverner"):
        return "Ian Taverner"
    if s == "Marcel Marcel":
        return "Marcel"
    if s in ("Brother Paul SFCBspokane", "Brother Paul SFBC Spokane"):
        return "Paul | SFBC Spokane"
    if plain(s) in ALIASES:
        return ALIASES[plain(s)]
    short = ROLE.sub("", s)
    if plain(short) in ALIASES:
        return ALIASES[plain(short)]
    return short if len(short.split()) >= 2 and "|" not in short else s


def generic(s):
    if "|" in s and not s.startswith("|"):
        return False
    if s in (
        "Other",
        "Interviews",
        "Topics for Dummies",
        "Unknown preacher",
        "Sermons",
        "Channel",
        "Documentaries",
    ):
        return True
    return bool(
        not s
        or s.isdigit()
        or re.search(
            r"\b(unknown|lastname|unattributed|salvation(?: resources)?|baptist church|sfbc\w*|livestream|the baptist bias|springcrest1611|soulwinning ?bc|anchor|stedfast)\b",
            s,
            re.I,
        )
    )


def event(r, raw):
    f = r["folder"].split("/")
    if not f[-1].isdigit():
        return None
    t = clean(r.get("file_title") or r["title"])
    m = re.match(
        r"(?:Q & A With )?((?:Pastor|Evangelist|Deacon) [A-Za-z]+|Bro Stucky|Bro [A-Za-z]+ [A-Za-z]+)\b",
        t,
        re.I,
    )
    if m:
        return name(m[1])
    if "Pastors " in t:
        return "Multiple speakers"
    return "Unconfirmed speaker"


TITLE = re.compile(
    r"\b(?:the )?title of (?:my|this|the|our) (?:sermon|message|preaching)(?: (?:this )?(?:morning|evening|afternoon|tonight|today|here|now)){0,3}[ ,]*(?:is|will be|was|is called|is going to be)\b[\s,:.\-]*",
    re.I,
)
INTRO = re.compile(
    r"\b(?:my name is|i am pastor|i['’]m pastor|this is pastor|this is brother|my name['’]s)\s+(?:(?:pastor|brother|evangelist|deacon) )?([\w'.-]+(?: [\w'.-]+){0,3})",
    re.I,
)


def announced(body):
    m = TITLE.search(body)
    if not m:
        return "", False
    latter = body[m.end() : m.end() + 280].strip(' "“')
    tokens = list(re.finditer(r"[\w’']+", latter))
    w = [x[0].lower() for x in tokens]
    for i in range(min(18, len(w) // 2), 1, -1):
        if w[:i] == w[i : 2 * i]:
            return latter[: tokens[i - 1].end()].strip(), True
    first = re.split(
        r"[.?!;]|, (?:and |now |so |if |look |turn |go |i |we )", latter, maxsplit=1, flags=re.I
    )[0].strip()
    if not first or len(first.split()) > 16:
        return "", False
    return first, False


def introduction(body):
    for m in INTRO.finditer(body):
        pieces = plain(m[1]).split()
        for i in range(min(3, len(pieces)), 1, -1):
            n = " ".join(pieces[:i])
            if n in ALIASES:
                return ALIASES[n]
    return None


def lines(path):
    if not path.exists():
        return []
    with gzip.open(path, "rt", encoding="utf-8-sig", errors="replace") as f:
        return list(cues(f.read(26000)))


def late_announcements(c):
    # Some conference or service recordings start preaching well after the opening.
    found = {}
    query = '"title of my sermon" OR "title of the sermon" OR "title of this sermon"'
    for sid, start, body in c.execute(
        """SELECT p.sermon,p.start,p.body FROM spoken
       JOIN passages p ON p.id=spoken.rowid JOIN sermons s ON s.id=p.sermon
       WHERE spoken MATCH ? AND s.duration>=1200 AND s.local=1 AND s.excluded IS NULL
       ORDER BY p.id""",
        (query,),
    ):
        if sid in found:
            continue
        found[sid] = None
        if start < 320:
            continue
        more = c.execute(
            "SELECT body FROM passages WHERE sermon=? AND start>? ORDER BY start LIMIT 1",
            (sid, start),
        ).fetchone()
        joined = body + " " + (more[0] if more else "")
        if re.search(
            r"just kidding|a future sermon|preached a sermon a long time ago|title of the sermon was",
            joined,
            re.I,
        ):
            continue
        said, twice = announced(joined)
        if said:
            found[sid] = (start, said, twice)
    return found


def edits(c, records, overrides, write=True):
    counts = Counter()
    out = []
    review = []
    late = late_announcements(c)
    incomplete = {
        r[0]
        for r in c.execute("""SELECT s.id FROM passages p JOIN sermons s ON s.id=p.sermon
        WHERE s.duration>=1200 AND s.local=1 AND s.excluded IS NULL GROUP BY p.sermon
        HAVING SUM(length(p.body))<s.duration OR
               MAX(CASE WHEN length(p.body)>140 THEN p.stop ELSE 0 END)<s.duration*0.52""")
    }
    indexed = {s["id"]: s for s in c.execute("SELECT id,local,duration,duplicate_of FROM sermons")}
    if write and (not indexed or set(indexed) != {r["id"] for r in records}):
        raise ValueError("Catalog and sermon index differ. Run python3 bible.py index first.")
    missing = set(overrides) - set(indexed)
    if missing:
        counts["corrections absent from catalog"] = len(missing)
    update = []
    for r in records:
        sid = r["id"]
        db = indexed.get(sid)
        if db is None:
            continue
        flags = []
        basis = []
        notes = {}
        file_title = clean(r.get("file_title") or r["title"])
        original = clean(r["title"])
        title = (
            original
            if original and plain(original) not in ("unknown title", "untitled", "unknown")
            else file_title
        )
        raw = r.get("folder_label", r["preacher"])
        speaker = name(r["preacher"])
        if generic(speaker) and not generic(name(raw)):
            speaker = name(raw)
        folder_person = re.fullmatch(
            r"_([A-Za-z]+)_SFBC(Spokane|Vancouver|Indianapolis)", r["folder"].split("/")[-1]
        )
        if generic(speaker) and folder_person:
            speaker = folder_person[1] + " | SFBC " + folder_person[2]
            basis.append("named speaker folder")
        conference = event(r, raw)
        if conference and (
            generic(speaker) or speaker == name(raw) or re.search(r"20[12]\d", speaker)
        ):
            speaker = conference
            basis.append("conference filename")
        elif conference and conference != speaker and speaker != "Multiple speakers":
            flags.append("conference attribution differs")
        if generic(speaker):
            speaker = "Unconfirmed speaker"
        if re.search(
            r"\bmen['’ ]?s preaching (?:night|service)\b|\bpreaching marathon\b", title, re.I
        ):
            speaker = "Multiple speakers"
            basis.append("event")
        if plain(title) in ("", "unknown title", "untitled", "unknown"):
            flags.append("missing title")
        same_person = plain(ROLE.sub("", name(raw))).split(" sfbc")[0] == plain(
            ROLE.sub("", speaker.split("|")[0].strip())
        )
        if (
            speaker != name(raw)
            and not generic(raw)
            and not conference
            and speaker != "Multiple speakers"
            and not same_person
        ):
            flags.append("site and folder disagree")
        if r.get("label_source") == "archive_conflict":
            notes["archive_conflicts"] = r.get("label_conflicts", [])
            flags.append("competing site records")
        if (
            r.get("site_labels")
            and len(set(name(l.get("preacher") or "") for l in r["site_labels"])) > 1
            and "competing site records" not in flags
        ):
            flags.append("competing site records")
        clip = "clip" in r["folder"].lower() or "excerpt from" in title.lower()
        kind = (
            "clip"
            if clip
            else "salvation resource"
            if r["folder"].startswith("01salvation")
            else "recording"
        )
        if db["local"]:
            first = lines(caption_path(sid))
            opening = " ".join(t[2] for t in first if t[0] < 390)
            speaker_intro = introduction(" ".join(t[2] for t in first if t[0] < 105))
            if speaker_intro:
                notes["introduced_name"] = speaker_intro
                if speaker_intro != speaker:
                    flags.append("self-introduction differs")
                else:
                    basis.append("opening introduction")
            announced_title, twice = announced(opening)
            extra = late.get(sid)
            if extra and not announced_title and not clip and speaker != "Multiple speakers":
                sec, announced_title, twice = extra
                notes["later_title_section"] = clock(sec)
                counts["later announcements"] += 1
            if announced_title and not clip and speaker != "Multiple speakers":
                notes["spoken_title"] = announced_title
                a, b = norm(announced_title), norm(title)
                label_tokens = set(plain(title).split())
                spoken_tokens = set(plain(announced_title).split())
                shared = (spoken_tokens & label_tokens) - {
                    "the",
                    "a",
                    "an",
                    "of",
                    "to",
                    "this",
                    "my",
                    "in",
                    "on",
                    "and",
                    "is",
                    "for",
                }
                if len(a) > 2 and (a in b or b in a):
                    basis.append("spoken title")
                elif not shared and len(a) >= 5:
                    flags.append("announced title differs")
                elif twice and len(shared) < 0.4 * len(spoken_tokens):
                    flags.append("check title wording")
                if twice:
                    notes["repeated"] = True
            if (
                not clip
                and db["duration"] >= 1200
                and re.match(r"^\d?\s*[A-Za-z]+\s+\d+\b", title)
                and "sermon" in r["folder"].lower()
            ):
                m = re.match(r"^((?:[123] )?[a-zA-Z]+) (\d{1,3})\b", title)
                if m:
                    chapters = re.findall(
                        r"\b" + re.escape(m[1]) + r"\s+(?:chapter\s+(?:number\s+)?)?(\d{1,3})\b",
                        opening,
                        re.I,
                    )
                    if (
                        len(chapters) >= 3
                        and chapters.count(m[2]) == 0
                        and Counter(chapters).most_common(1)[0][1] >= 3
                    ):
                        notes["frequent_opening_reference"] = (
                            m[1] + " " + Counter(chapters).most_common(1)[0][0]
                        )
                        flags.append("check chapter")
        if sid in overrides and not db["local"]:
            flags.append("correction source unavailable")
        if sid in overrides and db["local"]:
            x = overrides[sid]
            t = timecode(x["at"])
            near = " ".join(
                b
                for start, end, b in read_caption(caption_path(sid))
                if start <= t + 35 and end >= t - 5
            )
            if norm(x["evidence"]) not in norm(near):
                raise ValueError(f"{sid} correction evidence not found at {x['at']}")
            if "title" in x:
                title = x["title"]
            if "preacher" in x:
                speaker = name(x["preacher"])
            if "kind" in x:
                kind = x["kind"]
            flags = [f for f in flags if f not in x.get("dismiss", [])]
            basis.append("reviewed correction")
            notes["decision"] = x
            flags = [
                f
                for f in flags
                if not (
                    "title" in x
                    and f
                    in [
                        "announced title differs",
                        "check title wording",
                        "check chapter",
                        "missing title",
                    ]
                )
                and not (
                    "preacher" in x
                    and f
                    in [
                        "competing site records",
                        "self-introduction differs",
                        "site and folder disagree",
                        "conference attribution differs",
                    ]
                )
            ]
        if speaker == "Unconfirmed speaker":
            flags.append("speaker unconfirmed")
        if sid in incomplete or db["duplicate_of"] in incomplete:
            flags.append("possible partial transcript")
        if kind == "recording" and db["duration"] and db["duration"] < 600:
            kind = "short recording"
        if kind == "recording" and re.search(r"\b(documentary|trailer)\b", title, re.I):
            kind = "other video"
        if not db["local"] and not r["excluded"]:
            counts["no available text"] += 1
        if r["excluded"]:
            kind = "excluded"
            flags = []
        row = dict(
            id=sid,
            title=title,
            preacher=speaker,
            kind=kind,
            source_title=original,
            source_preacher=r["preacher"],
            checked_opening=bool(db["local"]),
            basis=basis or ["archive"],
            flags=flags,
            **notes,
        )
        counts["entries"] += 1
        counts["checked openings"] += int(row["checked_opening"])
        counts["normalized name"] += int(speaker != r["preacher"])
        counts.update(basis)
        counts.update(flags)
        if flags:
            review.append(row)
        out.append(row)
        update.append((title, speaker, sid))
    counts["review entries"] = len(review)
    if write:
        with c:
            c.executemany("UPDATE sermons SET title=?,preacher=? WHERE id=?", update)
        for file, items in ((AUDIT, out), (PENDING, review)):
            tmp = file.with_suffix(".tmp")
            tmp.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in items))
            tmp.replace(file)
        decisions = [r for r in out if "decision" in r]
        source = {r["id"]: r for r in records}
        rows = [
            "# Reviewed recording labels",
            "",
            "Each link points to the evidence for a decision. A time opens the source recording at that point where possible. Some cases retain the original label after review. The [machine-readable record](overrides.json) includes the reasons and short caption checks.",
            "",
            "| Recording | Archive label | Project label | Evidence |",
            "|---|---|---|---|",
        ]

        def cell(x):
            return x.replace("|", "·").replace("[", "(").replace("]", ")").replace(chr(10), " ")

        for r in sorted(decisions, key=lambda x: (x["preacher"], x["title"])):
            d = r["decision"]
            raw = source[r["id"]]
            from_ = (
                (raw.get("folder_label") or r["source_preacher"])
                + " · "
                + (raw.get("file_title") or r["source_title"])
            )
            to = r["preacher"] + " · " + r["title"]
            link = (
                raw["url"] + "#t=" + str(int(timecode(d["at"]))) if raw["url"] else raw["vtt_url"]
            )
            rows.append(
                "| `"
                + r["id"]
                + "` | "
                + cell(from_)
                + " | "
                + cell(to)
                + " | ["
                + d["at"]
                + "]("
                + link
                + ") |"
            )
        if len(decisions) == len(overrides):
            (ROOT / "curation" / "DECISIONS.md").write_text("\n".join(rows) + "\n")
        else:
            print("Some corrections could not be verified. Keeping the previous DECISIONS.md.")
        (LIB / "label-stats.json").write_text(json.dumps(counts, indent=2) + "\n")
    return counts


def reconcile():
    records = list(catalog())
    if not records:
        print("No sermon catalog. Skipping label updates.")
        return
    with closing(connect(write=True)) as c:
        stats = edits(c, records, json.loads(OVERRIDES.read_text()))
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    reconcile()
