"""Incremental, single-writer SQLite FTS5 index with a source-backed verse concordance."""

from __future__ import annotations

import gzip
import hashlib
import sys
import time
import zlib

from tools.core import (
    CAT,
    KJV,
    LIB,
    Matcher,
    caption_path,
    catalog,
    chunks,
    connect,
    read_caption,
    verses,
)


def scripture(c):
    digest = hashlib.sha256(KJV.read_bytes()).hexdigest()
    old = c.execute("SELECT value FROM meta WHERE key='kjv'").fetchone()
    if old and old[0] == digest:
        return
    rows = list(verses())
    if len(rows) != 31102 or len(set(r[0] for r in rows)) != 66:
        raise ValueError("Check KJV verse count")
    with c:
        c.execute("DELETE FROM verses")
        c.executemany("INSERT INTO verses VALUES(?,?,?,?,?)", rows)
        c.execute("INSERT INTO kjv_search(kjv_search) VALUES('rebuild')")
        c.execute("INSERT OR REPLACE INTO meta VALUES('kjv',?)", (digest,))
        c.execute("UPDATE sermons SET stamp=NULL")


def inventory(c):
    if not CAT.is_file():
        return
    stamp = str(CAT.stat().st_mtime_ns)
    old = c.execute("SELECT value FROM meta WHERE key='catalog'").fetchone()
    if old and old[0] == stamp:
        return
    with c:
        c.execute("UPDATE sermons SET excluded='absent from latest listing'")
        imported = c.executemany(
            """INSERT INTO sermons(id,title,preacher,folder,url,vtt_url,meta_url,excluded)
          VALUES(:id,:title,:preacher,:folder,:url,:vtt_url,:meta_url,:excluded)
          ON CONFLICT(id) DO UPDATE SET title=excluded.title, preacher=excluded.preacher, folder=excluded.folder,
          url=excluded.url,vtt_url=excluded.vtt_url,meta_url=excluded.meta_url,excluded=excluded.excluded""",
            catalog(),
        )
        if not imported.rowcount:
            raise ValueError("Empty catalog. The existing sermon index has been preserved.")
        # A reclassified or retired entry must also leave the full-text index.
        c.execute("""UPDATE sermons SET stamp=NULL WHERE duplicate_of IN
          (SELECT id FROM sermons WHERE excluded IS NOT NULL OR vtt_url IS NULL)""")
        c.execute("""DELETE FROM passages WHERE sermon IN
          (SELECT id FROM sermons WHERE excluded IS NOT NULL OR vtt_url IS NULL)""")
        c.execute("""UPDATE sermons SET local=0,stamp=NULL,duplicate_of=NULL,digest=NULL,issue=NULL
          WHERE excluded IS NOT NULL OR vtt_url IS NULL""")
        c.execute("DELETE FROM sermons WHERE excluded='absent from latest listing'")
        c.execute("INSERT OR REPLACE INTO meta VALUES('catalog',?)", (stamp,))


def queue(c):
    for r in c.execute(
        "SELECT id,stamp,local FROM sermons WHERE excluded IS NULL AND vtt_url IS NOT NULL ORDER BY local,id"
    ).fetchall():
        f = caption_path(r["id"])
        try:
            stamp = f.stat().st_mtime_ns
        except FileNotFoundError:
            stamp = 0
        if (stamp or r["local"]) and r["stamp"] != stamp:
            yield r["id"], f, stamp


def index_one(c, matcher, sid, path, stamp):
    lines = []
    issue = None
    if stamp:
        try:
            lines = read_caption(path)
            if not lines:
                raise ValueError("No valid WebVTT cues")
        # A transient I/O error should roll back this batch and retry on the
        # next run, not permanently mark an otherwise good caption unusable.
        except (ValueError, gzip.BadGzipFile, EOFError, zlib.error) as err:
            issue = str(err)
    # A content change can also invalidate an old duplicate's pointer.
    c.execute("UPDATE sermons SET stamp=NULL WHERE duplicate_of=?", (sid,))
    c.execute("DELETE FROM passages WHERE sermon=?", (sid,))
    digest = duplicate = None
    duration = 0
    if lines:
        duration = int(max(line[1] for line in lines) + 0.999)
        digest = hashlib.sha256(" ".join(t[2] for t in lines).encode()).hexdigest()
        copy = c.execute(
            """SELECT id FROM sermons WHERE digest=? AND id<>? AND duplicate_of IS NULL
            AND excluded IS NULL AND local=1 LIMIT 1""",
            (digest, sid),
        ).fetchone()
        if copy:
            duplicate = copy[0]
    c.execute(
        """UPDATE sermons SET stamp=?, local=?, duration=?, digest=?, duplicate_of=?, issue=? WHERE id=?""",
        (stamp, int(bool(lines)), duration, digest, duplicate, issue, sid),
    )
    if duplicate or not lines:
        return
    # A previously withheld caption can be queued again with the same mtime,
    # for example when it returns to the catalog. Check the new passages too.
    c.execute("DELETE FROM checked WHERE id=?", (sid,))
    tail = ""
    for start, stop, body in chunks(lines):
        n = c.execute(
            "INSERT INTO passages(sermon,start,stop,body) VALUES(?,?,?,?)", (sid, start, stop, body)
        ).lastrowid
        c.execute("INSERT INTO spoken(rowid,body) VALUES(?,?)", (n, body))
        found = matcher.find(body, tail)
        if found:
            c.executemany("INSERT INTO refs VALUES(?,?,?,?,?)", ((n, *x) for x in found))
        tail = body[-160:] + " "


def sync_active():
    """The sync lock covers discovery and downloads and is released on process exit."""
    import fcntl

    try:
        with (LIB / ".sync.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def build(follow=False):
    import fcntl

    LIB.mkdir(exist_ok=True)
    with (LIB / ".index.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("The indexer is already running.")
        c = connect(write=True)
        scripture(c)
        if "porter" in c.execute("SELECT sql FROM sqlite_master WHERE name='spoken'").fetchone()[0]:
            with c:
                c.execute("BEGIN IMMEDIATE")
                c.execute("DROP TABLE spoken")
                c.execute(
                    "CREATE VIRTUAL TABLE spoken USING fts5(body,content='passages',content_rowid='id',tokenize='unicode61')"
                )
                c.execute("INSERT INTO spoken(spoken) VALUES('rebuild')")
        matcher = None
        count = 0
        while True:
            inventory(c)
            todo = list(queue(c))
            if todo:
                if matcher is None:
                    matcher = Matcher(list(verses()))
                for i in range(0, len(todo), 25):
                    batch = todo[i : i + 25]
                    with c:
                        for item in batch:
                            index_one(c, matcher, *item)
                    count += len(batch)
                    if i % 250 == 0:
                        print("Processed", count, "transcripts in this run.", flush=True)
                continue
            if follow:
                if sync_active():
                    time.sleep(4)
                else:
                    # The last files may have arrived while queue() was scanning.
                    follow = False
                continue
            break
        from tools.quality import check

        check(c)
        c.execute("PRAGMA optimize")
        c.close()
        print("Index ready. Updated", count, "transcripts.", flush=True)


if __name__ == "__main__":
    build("--follow" in sys.argv)
