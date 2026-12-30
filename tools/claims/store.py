"""Versioned extraction queue and evidence validation. The source index remains read only."""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import re
import sqlite3
import time
import unicodedata
from contextlib import nullcontext
from functools import lru_cache
from pathlib import Path

from tools.audit import read_labels
from tools.claims.mining import DIR
from tools.claims.model import FIELDS, KINDS
from tools.core import (
    ROOT,
    book_names,
    caption_path,
    clock,
    connect,
    parse_ref,
    read_caption,
    timecode,
)

DB = DIR / "arguments.sqlite3"
REPORT = ROOT / "arguments"
VERSION = 1
STEP = 1500
STATIC = REPORT / "verified-inputs"


def stamp():
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())


def db(writer=False):
    if writer:
        DIR.mkdir(exist_ok=True)
        c = sqlite3.connect(DB, timeout=60)
        c.executescript("""PRAGMA journal_mode=WAL;
        PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY, digest TEXT,title TEXT,preacher TEXT,duration INT,
          url TEXT, vtt_url TEXT,flags TEXT,kind TEXT,alias TEXT,availability TEXT,revision TEXT,priority INT);
        CREATE TABLE IF NOT EXISTS jobs(sid TEXT,lo INT,hi INT,stage TEXT DEFAULT 'queued',
          attempts INT DEFAULT 0, after REAL DEFAULT 0, detail TEXT DEFAULT '',updated TEXT,
          PRIMARY KEY(sid,lo));
        CREATE INDEX IF NOT EXISTS todo ON jobs(stage,after);
        CREATE TABLE IF NOT EXISTS focus(sid TEXT,lo INT,rank INT UNIQUE,gain INT,reason TEXT,
          revision TEXT,PRIMARY KEY(sid,lo));
        CREATE TABLE IF NOT EXISTS results(sid TEXT,lo INT,hi INT,phase TEXT,description TEXT,
          payload TEXT, usage TEXT,stamp TEXT,PRIMARY KEY(sid,lo,phase));
        CREATE INDEX IF NOT EXISTS recent_results ON results(stamp,phase);
        CREATE TABLE IF NOT EXISTS arguments(id INTEGER PRIMARY KEY,sid TEXT,lo INT,start INT,stop INT,
          marker REAL,topic TEXT,kind TEXT,claim TEXT,grounds TEXT,reasoning TEXT,refs TEXT,
          objection TEXT,reply TEXT,speaker TEXT,anchor TEXT,caution TEXT,status TEXT);
        CREATE INDEX IF NOT EXISTS recording ON arguments(sid,lo,start);
        CREATE INDEX IF NOT EXISTS validation ON arguments(status);
        CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(topic,claim,grounds,reasoning,objection,reply,refs,content='arguments',content_rowid='id');
        CREATE TRIGGER IF NOT EXISTS add_arg AFTER INSERT ON arguments BEGIN
          INSERT INTO search(rowid,topic,claim,grounds,reasoning,objection,reply,refs)
          VALUES(new.id,new.topic,new.claim,new.grounds,new.reasoning,new.objection,new.reply,new.refs);
        END;
        CREATE TRIGGER IF NOT EXISTS del_arg AFTER DELETE ON arguments BEGIN
          INSERT INTO search(search,rowid,topic,claim,grounds,reasoning,objection,reply,refs)
          VALUES('delete',old.id,old.topic,old.claim,old.grounds,old.reasoning,old.objection,old.reply,old.refs);
        END;
        CREATE TABLE IF NOT EXISTS label_findings(sid TEXT,lo INT,evidence TEXT,PRIMARY KEY(sid,lo));
        CREATE TABLE IF NOT EXISTS retired(sid TEXT,revision TEXT,stamp TEXT,results TEXT);
        CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY,stamp TEXT,sid TEXT,lo INT,action TEXT,note TEXT);
        """)
    else:
        if not DB.exists():
            raise ValueError("Run python3 -m tools.claims.run plan first.")
        c = sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True, timeout=45)
    c.row_factory = sqlite3.Row
    return c


def event(c, sid, lo, action, note=""):
    c.execute(
        "INSERT INTO events(stamp,sid,lo,action,note) VALUES(?,?,?,?,?)",
        (stamp(), sid, lo, action, note),
    )


def sections(duration):
    # Combine a very short tail with the preceding section. No target time is omitted.
    edges = list(range(0, duration, STEP))
    if len(edges) > 1 and duration - edges[-1] < 150:
        edges.pop()
    return list(zip(edges, edges[1:] + [duration]))


def source_revision(r, meta):
    """Use the same fingerprint when planning work and accepting results."""
    if r["excluded"]:
        state = "excluded"
    elif not r["vtt_url"]:
        state = "no captions"
    elif r["issue"]:
        state = "unusable"
    elif not r["local"]:
        state = "not cached"
    elif r["duplicate_of"]:
        state = "exact text copy"
    else:
        state = "available"
    # Source bytes, timestamps, author and title all affect meaning and citation.
    fingerprint = [
        VERSION,
        r["digest"],
        r["stamp"],
        state,
        r["duplicate_of"],
        r["title"],
        r["preacher"],
        r["duration"],
        meta["flags"],
        meta["kind"],
    ]
    # The default segment size is part of version 1. Re-segment if that changes.
    if STEP != 1500:
        fingerprint.append(STEP)
    rev = hashlib.sha256(json.dumps(fingerprint).encode()).hexdigest()
    return state, rev


def plan(c):
    labels = {x["id"]: x for x in read_labels()}
    studied = set(
        re.findall(
            r"\b([0-9a-f]{16})\b", " ".join(p.read_text() for p in (ROOT / "doctrine").glob("*.md"))
        )
    )
    old = {x["id"]: x["revision"] for x in c.execute("SELECT id,revision FROM sources")}
    src = connect()
    rows = src.execute("SELECT * FROM sermons ORDER BY id").fetchall()
    src.close()
    if (
        not rows
        or len(labels) != len(rows)
        or any(
            r["id"] not in labels or any(labels[r["id"]][f] != r[f] for f in ("title", "preacher"))
            for r in rows
        )
    ):
        raise ValueError("Labels or source index are stale. Run python3 bible.py index first.")
    todo = []
    add = []
    for r in rows:
        sid = r["id"]
        meta = labels[sid]
        state, rev = source_revision(r, meta)
        priority = (
            0
            if sid in ("ee012688c0b6c562", "7f22389b838ad48e")
            else 1
            if sid in studied
            else 2
            if r["duration"] and r["duration"] >= 1200
            else 3
        )
        todo.append(
            (
                sid,
                r["digest"],
                r["title"],
                r["preacher"],
                r["duration"],
                r["url"],
                r["vtt_url"],
                json.dumps(meta["flags"]),
                meta["kind"],
                r["duplicate_of"],
                state,
                rev,
                priority,
            )
        )
        if old.get(sid) != rev and state == "available":
            add.extend((sid, lo, hi, stamp()) for lo, hi in sections(r["duration"]))
    changed = set(old) - {r[0] for r in todo if old.get(r[0]) == r[-2]}
    if (changed or add) and c.execute("SELECT 1 FROM focus LIMIT 1").fetchone():
        raise ValueError(
            "The caption snapshot changed. Reconcile the saved selection before replanning."
        )
    with c:
        for sid in changed:
            saved = [dict(r) for r in c.execute("SELECT * FROM results WHERE sid=?", (sid,))]
            if saved:
                c.execute(
                    "INSERT INTO retired VALUES(?,?,?,?)",
                    (sid, old[sid], stamp(), json.dumps(saved)),
                )
            for t in ("results", "arguments", "jobs", "label_findings"):
                c.execute(f"DELETE FROM {t} WHERE sid=?", (sid,))
            c.execute("DELETE FROM sources WHERE id=?", (sid,))
        c.executemany("INSERT OR REPLACE INTO sources VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", todo)
        c.executemany("INSERT OR IGNORE INTO jobs(sid,lo,hi,updated) VALUES(?,?,?,?)", add)
        event(
            c,
            "",
            0,
            "plan",
            f"{len(todo)} entries, {len(add)} new sections, {len(changed)} revisions",
        )
    return len(add)


@lru_cache(maxsize=1)
def refs():
    c = connect()
    names = book_names(c.execute("SELECT DISTINCT book_id,book FROM verses"))
    bound = {
        (r[0], r[1]): r[2]
        for r in c.execute("SELECT book_id,chapter,max(verse) FROM verses GROUP BY book_id,chapter")
    }
    titles = dict(c.execute("SELECT DISTINCT book_id,book FROM verses"))
    c.close()
    return names, bound, titles


def ref_info(s):
    if not isinstance(s, str) or not re.fullmatch(
        r"[a-zA-Z0-9. ]+(?:\s*:\s*[0-9]+(?:\s*[-–]\s*[0-9]+)?)?", s.strip()
    ):
        raise ValueError("Malformed Scripture reference")
    names, bound, titles = refs()
    namekey = re.sub("[^a-z0-9]", "", s.lower())
    if namekey in names:
        b = names[namekey]
        return b, 0, 0, 0, titles[b]
    b, ch, l, h = parse_ref(s, names)
    if (b, ch) not in bound or (h == 999 and ":" in s) or (h != 999 and bound[b, ch] < h):
        raise ValueError("No KJV range " + s)
    return (
        b,
        ch,
        l,
        h,
        titles[b] + " " + str(ch) + (f":{l}" + (f"-{h}" if h != l else "") if h != 999 else ""),
    )


def tokens(text):
    return re.findall(
        r"[^\W_]+(?:'[^\W_]+)*", unicodedata.normalize("NFKC", text).casefold().replace("’", "'")
    )


class Evidence:
    def __init__(self, lines):
        self.lines = lines
        self.words = []
        self.starts = {}
        self.cue_index = []
        for i, (_, _, text) in enumerate(lines):
            for word in tokens(text):
                self.starts.setdefault(word, []).append(len(self.words))
                self.words.append(word)
                self.cue_index.append(i)

    def locate(self, anchor, t, u):
        needle = tokens(anchor)
        if len(anchor) > 190 or not 4 <= len(needle) <= 10:
            raise ValueError("Locator needs 4 to 10 words")
        candidates = []
        for pos in self.starts.get(needle[0], []):
            i = self.cue_index[pos]
            a, b, _ = self.lines[i]
            if a > u + 2 or b < t - 2 or self.words[pos : pos + len(needle)] != needle:
                continue
            j = self.cue_index[pos + len(needle) - 1]
            if self.lines[j][0] <= u + 2 and self.lines[j][1] - a < 100:
                candidates.append(a)
        if not candidates:
            raise ValueError("Anchor missing at supplied time")
        return min(candidates, key=lambda x: abs(x - t))


def validate(data, row, lo, hi, lines):
    if not isinstance(data, dict) or data.get("id") != row["id"]:
        raise ValueError("Wrong recording ID")
    if not isinstance(data.get("scope"), str) or not data["scope"].strip():
        raise ValueError("Missing scope")
    if not isinstance(data.get("arguments"), list):
        raise ValueError("Missing arguments array")  # noqa: TRY004
    ev = Evidence(lines)
    rows = []
    issues = []
    for i, raw in enumerate(data["arguments"]):
        try:
            if not isinstance(raw, dict) or set(raw) != set(FIELDS):
                raise ValueError("Schema mismatch")
            if not all(isinstance(raw[k], str) for k in FIELDS if k != "references"):
                raise ValueError("Invalid text field")
            if not all(
                raw[k].strip() for k in ("claim", "topic", "grounds", "reasoning", "anchor")
            ):
                raise ValueError("Missing reasoning or locator")
            if raw["kind"] not in KINDS:
                raise ValueError("Unknown kind")
            if not isinstance(raw["references"], list) or not all(
                isinstance(v, str) for v in raw["references"]
            ):
                raise ValueError("Invalid references")
            start = timecode(raw["start"])
            end = timecode(raw["end"])
            if not (lo <= start < hi and start < end <= row["duration"] + 2):
                raise ValueError("Outside the supplied interval")
            if end > hi + 104:
                raise ValueError("Evidence exceeds context")
            ts = int(start)
            te = math.ceil(end)
            m = ev.locate(raw["anchor"], ts, te)
            citations = list(dict.fromkeys(ref_info(r)[4] for r in raw["references"]))
            item = dict(raw, references=citations)
            rows.append((ts, te, m, item))
        except (ValueError, TypeError, OverflowError) as e:
            issues.append((i, str(e)))
    return rows, issues


def review_requires_hold(audit):
    if not isinstance(audit, dict) or not isinstance(audit.get("uncertain"), bool):
        raise ValueError("Missing or invalid review decision")
    findings = audit.get("label_findings", [])
    if not isinstance(findings, list):
        raise ValueError("Invalid review label findings")
    return audit["uncertain"] or bool(findings)


def store_result(c, sid, lo, phase, data, usage, lines, hold=False, outer=False, indexed=False):
    if phase not in ("reader", "review"):
        raise ValueError("Unknown reading phase")
    row = c.execute("SELECT * FROM sources WHERE id=?", (sid,)).fetchone()
    job = c.execute("SELECT * FROM jobs WHERE sid=? AND lo=?", (sid, lo)).fetchone()
    hi = job["hi"]
    validated, issues = validate(data, row, lo, hi, lines)
    if issues and not hold:
        raise ValueError(str(issues[:6]))
    if phase == "review":
        if not c.execute(
            "SELECT 1 FROM results WHERE sid=? AND lo=? AND phase='reader'", (sid, lo)
        ).fetchone():
            raise ValueError(f"Missing reader payload for {sid} at {lo}")
        hold = review_requires_hold(data.get("audit")) or hold
    state = "extracted" if phase == "reader" else "held" if hold or issues else "done"
    status = (
        "needs review" if state == "held" or issues else "checked" if phase == "review" else "draft"
    )
    if indexed:
        if phase != "reader" or issues or hold:
            raise ValueError("Only clean first readings can be indexed directly.")
        state = "indexed"
        status = "anchored"
    with nullcontext(c) if outer else c:
        c.execute(
            "INSERT OR REPLACE INTO results VALUES(?,?,?,?,?,?,?,?)",
            (
                sid,
                lo,
                hi,
                phase,
                data["scope"],
                json.dumps(data, ensure_ascii=False),
                json.dumps(usage),
                stamp(),
            ),
        )
        if phase == "review":
            findings = data["audit"].get("label_findings", [])
            if findings:
                c.execute(
                    "INSERT OR REPLACE INTO label_findings VALUES(?,?,?)",
                    (sid, lo, json.dumps(findings, ensure_ascii=False)),
                )
            else:
                c.execute("DELETE FROM label_findings WHERE sid=? AND lo=?", (sid, lo))
        c.execute("DELETE FROM arguments WHERE sid=? AND lo=?", (sid, lo))
        c.executemany(
            """INSERT INTO arguments(sid,lo,start,stop,marker,topic,kind,claim,grounds,reasoning,refs,
             objection,reply,speaker,anchor,caution,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            [
                (
                    sid,
                    lo,
                    t,
                    u,
                    m,
                    x["topic"],
                    x["kind"],
                    x["claim"],
                    x["grounds"],
                    x["reasoning"],
                    json.dumps(x["references"]),
                    x["objection"],
                    x["reply"],
                    x["speaker"],
                    x["anchor"],
                    x["caution"],
                    status,
                )
                for t, u, m, x in validated
            ],
        )
        c.execute(
            "UPDATE jobs SET stage=?,attempts=0,after=0,detail=?,updated=? WHERE sid=? AND lo=?",
            (state, str(issues[:5]) if issues else "", stamp(), sid, lo),
        )
        event(c, sid, lo, phase, f"{len(validated)} anchored, {len(issues)} invalid, {state}")
    return len(validated), issues


def import_full(c, path, origin="full recording agent"):
    data = json.loads(
        gzip.decompress(Path(path).read_bytes())
        if str(path).endswith(".gz")
        else Path(path).read_text()
    )
    sid = data["id"]
    r = c.execute("SELECT * FROM sources WHERE id=?", (sid,)).fetchone()
    if not r or r["availability"] != "available":
        raise ValueError("Recording is not a primary text")
    lines = read_caption(caption_path(sid))
    items, issues = validate(data, r, 0, r["duration"], lines)
    if issues:
        raise ValueError(f"{sid} invalid items: {issues}")
    with c:
        for job in c.execute(
            "SELECT * FROM jobs WHERE sid=? AND stage='queued'", (sid,)
        ).fetchall():
            subset = [x for start, end, m, x in items if job["lo"] <= start < job["hi"]]
            doc = dict(
                data,
                arguments=subset,
                scope="Whole-recording reader’s summary. The entries below cover "
                + clock(job["lo"])
                + "–"
                + clock(job["hi"])
                + ". "
                + data["scope"],
            )
            store_result(c, sid, job["lo"], "reader", doc, {"origin": origin}, lines, outer=True)
    print(sid, len(items), "anchored items")
