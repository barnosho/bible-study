"""Private study library. All managed data paths are relative to this project."""

from __future__ import annotations

import csv
import gzip
import html
import json
import math
import re
import sqlite3
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "library"
DB = LIB / "study.sqlite3"
KJV = ROOT / "scripture" / "kjv.tsv"
CAT = LIB / "catalog.jsonl"
SCHEMA_VERSION = 1


def connect(path=DB, write=False):
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path, timeout=45)
        con.executescript("""PRAGMA journal_mode=WAL;
        PRAGMA synchronous=NORMAL;
        PRAGMA cache_size=-64000;
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT);
        CREATE TABLE IF NOT EXISTS checked(id TEXT PRIMARY KEY,stamp INTEGER);
        CREATE TABLE IF NOT EXISTS verses(book_id INTEGER, book TEXT, chapter INTEGER, verse INTEGER, text TEXT,
            PRIMARY KEY(book_id,chapter,verse));
        CREATE VIRTUAL TABLE IF NOT EXISTS kjv_search USING fts5(text,content='verses',tokenize='unicode61');
        CREATE TABLE IF NOT EXISTS sermons(id TEXT PRIMARY KEY,title TEXT,preacher TEXT,folder TEXT,
            url TEXT,vtt_url TEXT,meta_url TEXT,excluded TEXT,local INTEGER DEFAULT 0,
            stamp INTEGER,digest TEXT,duration INTEGER, duplicate_of TEXT, issue TEXT);
        CREATE INDEX IF NOT EXISTS digest_idx ON sermons(digest);
        CREATE INDEX IF NOT EXISTS duplicate_idx ON sermons(duplicate_of);
        CREATE TABLE IF NOT EXISTS passages(id INTEGER PRIMARY KEY, sermon TEXT, start INTEGER, stop INTEGER, body TEXT);
        CREATE INDEX IF NOT EXISTS sermon_idx ON passages(sermon,start);
        CREATE VIRTUAL TABLE IF NOT EXISTS spoken USING fts5(body,content='passages',content_rowid='id',tokenize='unicode61');
        CREATE TRIGGER IF NOT EXISTS passages_del AFTER DELETE ON passages BEGIN
          INSERT INTO spoken(spoken,rowid,body) VALUES('delete',old.id,old.body);
        END;
        CREATE TABLE IF NOT EXISTS refs(passage INTEGER REFERENCES passages(id) ON DELETE CASCADE,
            book_id INTEGER, chapter INTEGER, verse INTEGER, kind TEXT);
        CREATE INDEX IF NOT EXISTS ref_idx ON refs(book_id,chapter,verse);
        CREATE INDEX IF NOT EXISTS ref_passage ON refs(passage);
        """)
        con.execute("INSERT OR IGNORE INTO meta VALUES('version',?)", (str(SCHEMA_VERSION),))
        con.commit()
    else:
        if not path.exists():
            raise SystemExit("Build the library first with python3 bible.py index")
        con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    try:
        version = con.execute("SELECT value FROM meta WHERE key='version'").fetchone()
    except sqlite3.Error:
        con.close()
        raise
    if version is None or version[0] != str(SCHEMA_VERSION):
        con.close()
        raise SystemExit(
            "The search index schema has changed. See README.md for the rebuild command."
        )
    return con


def verses(path=KJV):
    with path.open(encoding="utf-8-sig", newline="") as source:
        for r in csv.DictReader(source, delimiter="\t"):
            yield int(r["book_id"]), r["book"], int(r["chapter"]), int(r["verse"]), r["text"]


def caption_path(sid):
    if not re.fullmatch("[a-f0-9]{16}", sid):
        raise ValueError("Invalid sermon ID")
    return LIB / "captions" / sid[:2] / (sid + ".vtt.gz")


def catalog(path=None):
    if path is None:
        path = CAT
    if path.is_file():
        seen = set()
        with path.open(encoding="utf-8") as f:
            for number, line in enumerate(f, 1):
                row = json.loads(line)
                sid = row.get("id") if isinstance(row, dict) else None
                if not isinstance(sid, str) or not re.fullmatch("[a-f0-9]{16}", sid) or sid in seen:
                    raise ValueError(f"Invalid or duplicate catalog ID on line {number}")
                seen.add(sid)
                yield row


def timecode(s):
    if not re.fullmatch(r"\d+(?::[0-5]?\d){0,2}(?:[.,]\d+)?", s):
        raise ValueError("Use seconds, mm:ss or hh:mm:ss")
    t = 0.0
    for part in s.replace(",", ".").split(":"):
        t = t * 60 + float(part)
    if not math.isfinite(t):
        raise ValueError("Timestamp is too large.")
    return t


def clock(n):
    m, s = divmod(int(n), 60)
    h, m = divmod(m, 60)
    return (f"{h}:" if h else "") + f"{m:02}:{s:02}"


TIME = re.compile(r"(?m)^\s*((?:\d+:)?\d+:\d+[.,]\d+)\s*-->\s*((?:\d+:)?\d+:\d+[.,]\d+)[^\n]*\n")
TAG = re.compile(r"<[^>]+>")


def cues(raw):
    """WebVTT, including numbered cues, multi-line captions and hour fields."""
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    ends = list(TIME.finditer(raw))
    last = None
    for i, m in enumerate(ends):
        start, stop = map(timecode, m.groups())
        body = (
            raw[m.end() : ends[i + 1].start() if i + 1 < len(ends) else None]
            .split("\n\n", 1)[0]
            .strip()
        )
        body = html.unescape(TAG.sub("", body))
        body = " ".join(body.split())
        if not body or stop <= start:
            continue
        if last and last[2] == body and start < last[1]:
            continue
        last = (start, stop, body)
        yield last


def read_caption(path):
    with gzip.open(path, "rt", encoding="utf-8-sig", errors="replace") as f:
        return list(cues(f.read()))


def chunks(lines):
    block = []
    for start, stop, body in lines:
        if block and (start - block[0][0] >= 70 or start - block[-1][1] > 20):
            yield int(block[0][0]), int(block[-1][1] + 0.999), " ".join(x[2] for x in block)
            block = []
        block.append((start, stop, body))
    if block:
        yield int(block[0][0]), int(block[-1][1] + 0.999), " ".join(x[2] for x in block)


def norm(s):
    return re.sub("[^a-z0-9]", "", s.lower())


def book_names(rows):
    names = {}
    for i, b, *_ in rows:
        names[norm(b)] = i
        if b[0].isnumeric():
            for n in (["1st", "first", "i"], ["2nd", "second", "ii"], ["3rd", "third", "iii"])[
                int(b[0]) - 1
            ]:
                names[n + norm(b[1:])] = i
    names.update(
        psalm=19,
        ps=19,
        psa=19,
        jn=43,
        mt=40,
        matt=40,
        mk=41,
        lk=42,
        songofsongs=22,
        canticles=22,
        rom=45,
        gen=1,
        ex=2,
        rev=66,
        revelations=66,
        heb=58,
        eph=49,
        jas=59,
        gal=48,
        **{"1cor": 46, "2cor": 47, "1jn": 62, "2jn": 63, "3jn": 64},
    )
    return names


def parse_ref(s, books):
    m = re.fullmatch(
        r"([a-zA-Z0-9.\s]+?)(\d{1,3})(?:\s*:\s*(\d{1,3})(?:\s*[-–]\s*(\d{1,3}))?)?",
        s.strip(),
    )
    if not m or norm(m[1]) not in books:
        raise ValueError("Give a book and chapter, e.g. Romans 4 or 1 John 5:11-13")
    lo = int(m[3] or 1)
    hi = int(m[4] or m[3] or 999)
    # 999 marks a chapter lookup and must never be accepted as an explicit verse.
    if not 0 < lo <= hi or int(m[2]) < 1 or (m[3] and hi == 999):
        raise ValueError("Invalid reference range")
    return books[norm(m[1])], int(m[2]), lo, hi


WORDS = re.compile(r"[a-z0-9]+")
NUMS = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
NUMBER = r"(?:\d{1,3}|" + "|".join(NUMS[1:]) + r")\b"


def number(token):
    return int(token) if token.isdigit() else NUMS.index(token)


class Matcher:
    """Reference candidates only. A shared phrase is never a doctrinal attribution."""

    def __init__(self, rows):
        self.bookmap = book_names(rows)
        self.lengths = defaultdict(int)
        self.phrases = {}
        pat = set()
        for bid, book, ch, v, text in rows:
            self.lengths[bid, ch] = max(self.lengths[bid, ch], v)
            pat.add(book.lower())
            words = WORDS.findall(text.lower())
            for j in range(len(words) - 7):
                phrase = " ".join(words[j : j + 8])
                value = (bid, ch, v)
                if self.phrases.setdefault(phrase, value) != value:
                    self.phrases[phrase] = None
        for b in list(pat):
            if b[0].isdigit():
                pat.update(
                    i + b[1:]
                    for i in [("first", "1st"), ("second", "2nd"), ("third", "3rd")][int(b[0]) - 1]
                )
        pat.update(["psalm", "revelations", "song of songs"])
        self.spoken = re.compile(
            r"\b("
            + "|".join(sorted(pat, key=len, reverse=True))
            + r")\s*,?\s+(?:chapter\s+(?:number\s+)?)?("
            + NUMBER
            + r")(?:(?:\s*[:,\-]?\s*(?:(?:and\s+)?verse\s+(?:number\s+)?|[:\-]\s*))("
            + NUMBER
            + r"))?"
        )

    def find(self, body, tail=""):
        lower = body.lower()
        tail = tail.lower()
        matches = set()
        for m in self.spoken.finditer(tail[-60:] + lower):
            if m.end() <= len(tail[-60:]):
                continue
            b = self.bookmap[norm(m[1])]
            ch = number(m[2])
            v = number(m[3]) if m[3] else 0
            if (b, ch) in self.lengths and v <= self.lengths[b, ch]:
                matches.add((b, ch, v, "reference" if v else "chapter"))
        words = WORDS.findall(tail)[-7:] + WORDS.findall(lower)
        for j in range(len(words) - 7):
            found = self.phrases.get(" ".join(words[j : j + 8]))
            if found:
                matches.add((*found, "wording"))
        return sorted(matches)
