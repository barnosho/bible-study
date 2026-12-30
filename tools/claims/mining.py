"""Corpus-wide extraction of explicit reason/consequence language. These are leads, never attributed doctrine."""

from __future__ import annotations

import bisect
import json
import os
import re
import sqlite3
from concurrent.futures import ProcessPoolExecutor

from tools.core import LIB, caption_path, connect, read_caption

DIR = LIB / "arguments"
LEADS = DIR / "evidence.sqlite3"
# Adjacency alone does not establish a speaker's position. Save exact context and direction for inspection.
patterns = {
    "reason": r"because|for the (?:simple )?reason that|on the grounds that|the reason (?:for (?:that|this)|why) is|seeing (?:as|that)|inasmuch as",
    "consequence": r"therefore|that['’]s (?:why|how come)|for this (?:very )?reason|that is why|for that reason|so (?:what|we (?:see|know|can see|can conclude|understand))|it follows that|what (?:this|that) (?:tells|shows|proves)|this (?:proves|shows|demonstrates) (?:that|how)|which (?:shows|proves|means) that",
    "interpretation": r"what (?:he|that|this|it) (?:means|is saying|is teaching)|in other words|the point (?:of (?:this|the) (?:verse|passage)|here) is|what does (?:that|this|it) mean|that means|that doesn['’]?t mean|(?:he|this verse|the bible|that passage) (?:is )?(?:teaches|says|teaching|talking about)",
    "challenge": r"you (?:might|may|would|could) say|you say|some(?:one|body| people) (?:will |might |would )?(?:say|says|think|believe|claim|argue)|people (?:will |like to )?(?:argue|say|claim)|the objection|how (?:can|do) (?:we|you) know|but (?:then )?what about|how (?:can|could) (?:that|this) be",
    "contrast": r"but (?:notice|look (?:at|what)|the bible|the scripture|in reality|what does|that['’]?s not|that is not|it says)|on the other hand|the difference (?:is|between)|contrary to|it doesn['’]?t say|does not say|that['’]?s (?:simply )?(?:false|wrong|not true)",
    "application": r"we (?:ought|have|need) to|we should|what (?:we|you) (?:ought|need) to do|you (?:ought|need) to|our job is|the application|apply (?:this|that) to",
}
PIVOT = re.compile(
    r"\b(?:" + "|".join(f"(?P<{k}>{v})" for k, v in patterns.items()) + r")\b", re.IGNORECASE
)
FAITH = re.compile(
    r"\b(?:god|lord|jesus|christ|bible|truth|word of god|scriptures?|passage|verse|saved|saviou?r|church|baptis\w+|faith|works|gospel|resurrection|doctrine|commandment|justif\w+|righteous\w*|believ\w+|law|pray\w*|holy|sin|sins|salvation|heaven|hell|repent\w*|soul|prophe\w+|tribulation|preach\w*|disciples?|testament|covenant|father|spirit|christian\w*|apostle|eternal|eternity|grace|merc\w+|worship|marriage|husband|wives|forgiv\w*|peter|paul|moses|abraham|israel|dios|creer|cristo|biblia|iglesia)\b",
    re.IGNORECASE,
)
SENT = re.compile(r"(?<=[.!?])\s+(?=[^\s])")
WORD = re.compile(r"[^\W\d_]", re.UNICODE)


def analyze(pair):
    sid, digest = pair
    lines = read_caption(caption_path(sid))
    visible, characters, gaps, hits = scan_cues(sid, lines)
    return sid, digest, len(lines), visible, characters, json.dumps(gaps), hits


def scan_cues(sid, lines):
    """Scan the same timed text for both the lead index and independent review."""
    gaps = []
    hits = []
    char = 0
    starts = []
    parts = []
    times = []
    last = 0
    for a, b, txt in lines:
        if not WORD.search(txt):
            continue
        if a - last >= 75:
            gaps.append((int(last), int(a)))
        last = max(b, last)
        starts.append(char)
        parts.append(txt)
        times.append((a, b))
        char += len(txt) + 1
    if lines and lines[-1][1] - last >= 75:
        gaps.append((int(last), int(lines[-1][1])))
    text = " ".join(parts)
    boundaries = [0] + [m.end() for m in SENT.finditer(text)] + [len(text)]
    last_label = None
    last_at = -70
    for m in PIVOT.finditer(text):
        k = m.lastgroup
        at = m.start()
        p = bisect.bisect_right(boundaries, at) - 1
        left = max(at - 285, boundaries[p])
        if at - left < 52 and p > 0:
            left = max(at - 285, boundaries[p - 1])
        right = min(at + 320, boundaries[p + 1])
        if right - m.end() < 61 and p + 2 < len(boundaries):
            right = min(at + 320, boundaries[p + 2])
        ix = bisect.bisect_right(starts, at) - 1
        begin = bisect.bisect_right(starts, left) - 1
        end = bisect.bisect_right(starts, right - 1) - 1
        if times[end][1] - times[begin][0] > 150:
            continue
        L = text[left:at].strip()
        R = text[m.end() : right].strip()
        if left == at - 285:
            L = L.partition(" ")[2]
        if right == at + 320:
            R = R.rpartition(" ")[0]
        if min(len(L), len(R)) < 10:
            continue
        if not FAITH.search(text, left, right):
            continue
        if k == last_label and at - last_at < 70:
            continue
        last_label = k
        last_at = at
        hits.append(
            (
                sid,
                int(times[begin][0]),
                int(times[ix][0]),
                int(times[end][1] + 0.999),
                k,
                L,
                m[0],
                R,
            )
        )
    return len(parts), len(text), gaps, hits


def build(workers=4):
    DIR.mkdir(exist_ok=True)
    temp = DIR / "evidence.pending"
    if temp.exists():
        temp.unlink()
    src = connect()
    # Read each distinct eligible recording in full, even where no explicit English markers occur.
    batches = list(
        map(
            tuple,
            src.execute(
                "SELECT id,digest FROM sermons WHERE local AND excluded IS NULL AND duplicate_of IS NULL ORDER BY id"
            ),
        )
    )
    src.close()
    c = sqlite3.connect(temp)
    c.executescript("""PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;
    CREATE TABLE scan(id TEXT PRIMARY KEY,digest TEXT,cues INT,lexical_cues INT,characters INT,gaps TEXT,hits INT);
    CREATE TABLE moves(id INTEGER PRIMARY KEY,sid TEXT,start INT,pivot INT,stop INT,relation TEXT,before_text TEXT,connector TEXT,after_text TEXT);
    """)
    with ProcessPoolExecutor(workers) as pool:
        for i in range(0, len(batches), 120):
            for sid, digest, count, visible, n, gaps, rows in pool.map(
                analyze, batches[i : i + 120], chunksize=3
            ):
                c.execute(
                    "INSERT INTO scan VALUES(?,?,?,?,?,?,?)",
                    (sid, digest, count, visible, n, gaps, len(rows)),
                )
                c.executemany(
                    "INSERT INTO moves(sid,start,pivot,stop,relation,before_text,connector,after_text) VALUES(?,?,?,?,?,?,?,?)",
                    rows,
                )
            c.commit()
            if i % 600 == 0:
                print(
                    f"Inspected {min(i + 120, len(batches))}/{len(batches)} transcripts", flush=True
                )
    c.executescript("""CREATE INDEX section_lookup ON moves(sid,pivot);
    CREATE INDEX relation_lookup ON moves(relation);
    CREATE VIRTUAL TABLE move_search USING fts5(before_text,connector,after_text,content='moves',content_rowid='id',tokenize='unicode61');
    INSERT INTO move_search(move_search) VALUES('rebuild');""")
    print(c.execute("select count(*),sum(cues),sum(hits),sum(gaps!='[]') from scan").fetchone())
    if c.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise ValueError("Index failed verification")
    c.close()
    os.replace(temp, LEADS)


if __name__ == "__main__":
    build()
