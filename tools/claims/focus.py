"""Freeze the approved chapter and reasoning cue selection without altering captions."""

import csv
import fcntl
import heapq
import sqlite3
from bisect import bisect_right
from collections import defaultdict
from contextlib import closing

from tools.claims.mining import LEADS
from tools.claims.store import DIR, STEP, db, event, stamp
from tools.core import connect, clock


def features(jobs, passages, evidence):
    """Match the simulation's non-overlapping caption blocks, assigned by block start."""
    first, last = {}, {}
    for i, j in enumerate(jobs):
        first.setdefault(j["sid"], i)
        last[j["sid"]] = i
    cues = defaultdict(list)
    for sid, pivot, relation in evidence.execute(
        "SELECT sid,pivot,relation FROM moves ORDER BY id"
    ):
        cues[sid].append((pivot, relation))
    keys = [set() for _ in jobs]
    for pid, sid, a, b in passages.execute("SELECT id,sermon,start,stop FROM passages"):
        if sid not in first:
            continue
        i = min(last[sid], first[sid] + a // STEP)
        points = cues[sid]
        k = bisect_right(points, (a - 1, "z"))
        tags = set()
        while k < len(points) and points[k][0] < b:
            tags.add(points[k][1])
            k += 1
        for book, ch in passages.execute(
            "SELECT book_id,chapter FROM refs WHERE passage=?", (pid,)
        ):
            for tag in tags or ("none",):
                keys[i].add((jobs[i]["preacher"], book, ch, tag))
    return keys


def select(jobs, keys):
    queued = {i for i, j in enumerate(jobs) if j["stage"] == "queued"}
    covered = set().union(
        *(keys[i] for i, j in enumerate(jobs) if j["stage"] in ("done", "indexed"))
    )
    target = set().union(*(keys[i] for i in queued)) - covered
    required = {
        i
        for i in queued
        if jobs[i]["priority"] < 2
        or jobs[i]["flags"] != "[]"
        or jobs[i]["kind"] in ("discussion", "event")
        or jobs[i]["preacher"] in ("Multiple speakers", "Unconfirmed speaker")
    }
    chosen = []

    def add(i, why):
        j = jobs[i]
        chosen.append(
            (j["sid"], j["lo"], len(chosen) + 1, len(keys[i] - covered), why, j["revision"])
        )
        covered.update(keys[i])

    for i in sorted(required, key=lambda x: (jobs[x]["priority"], x)):
        add(i, "priority or attribution review")
    # Recompute the best remaining score lazily. Lower recording ID and start break ties.
    q = [(-len(keys[i] - covered), i) for i in queued - required]
    heapq.heapify(q)
    while q:
        score, i = heapq.heappop(q)
        gain = len(keys[i] - covered)
        if -score != gain:
            heapq.heappush(q, (-gain, i))
        elif gain:
            add(i, "additional combinations")
        else:
            break
    if not target.issubset(covered) or sum(x[3] for x in chosen) != len(target):
        raise ValueError("Selection did not cover all targeted combinations.")
    return chosen, len(target), len(required)


def export(c):
    path = DIR / "selection.tsv"
    with path.with_suffix(".tmp").open("w", newline="") as out:
        w = csv.writer(out, delimiter="\t")
        w.writerow(["rank", "id", "from", "to", "new_combinations", "basis", "preacher", "title"])
        for x in c.execute("""SELECT f.rank,f.sid,f.lo,j.hi,f.gain,f.reason,s.preacher,s.title
                            FROM focus f JOIN jobs j USING(sid,lo) JOIN sources s ON s.id=f.sid
                            ORDER BY f.rank"""):
            w.writerow([x[0], x[1], clock(x[2]), clock(x[3]), *x[4:]])
    path.with_suffix(".tmp").replace(path)


def activate(c):
    if c.execute("SELECT 1 FROM focus LIMIT 1").fetchone():
        export(c)
        print("Keeping the existing selection.")
        return
    jobs = c.execute("""SELECT j.sid,s.preacher,j.lo,j.hi,j.stage,s.flags,s.priority,s.kind,s.revision
                    FROM jobs j JOIN sources s ON s.id=j.sid ORDER BY j.sid,j.lo""").fetchall()
    if sum(j["stage"] == "queued" for j in jobs) != 31030:
        raise ValueError("The pending queue differs from the approved snapshot.")
    with (
        closing(connect()) as p,
        closing(sqlite3.connect(LEADS.as_uri() + "?mode=ro", uri=True)) as m,
    ):
        chosen, size, base = select(jobs, features(jobs, p, m))
    if (len(chosen), size) != (8371, 55314):
        raise ValueError(f"Different selection: {len(chosen)} sections, {size} combinations")
    with c:
        c.executemany("INSERT INTO focus VALUES(?,?,?,?,?,?)", chosen)
        deferred = c.execute(
            """UPDATE jobs SET stage='deferred',updated=?
                    WHERE stage='queued' AND NOT EXISTS
                    (SELECT 1 FROM focus f WHERE f.sid=jobs.sid AND f.lo=jobs.lo)""",
            (stamp(),),
        ).rowcount
        if deferred != 22659:
            raise ValueError("Unexpected number of deferred sections")
        event(
            c,
            "",
            0,
            "focus",
            f"{len(chosen)} selected, {base} priority, {size} combinations, {deferred} deferred",
        )
    export(c)
    print(dict(c.execute("SELECT stage,count(*) FROM jobs GROUP BY 1")))
    print("Selected", len(chosen), "priority", base, "combinations", size)


if __name__ == "__main__":
    with (DIR / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(db(True)) as connection:
            activate(connection)
