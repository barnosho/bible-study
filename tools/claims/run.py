"""Run a finite, restartable extraction and independent review of the local caption snapshot."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from tools.claims import model, quality
from tools.claims.store import (
    DIR,
    Evidence,
    db,
    event,
    import_full,
    plan,
    ref_info,
    stamp,
    store_result,
    validate,
)
from tools.core import caption_path, clock, connect, read_caption, timecode

HEART = DIR / "status.json"
LOCK = DIR / "worker.lock"
STOP = DIR / "pause"
RESERVE = DIR / "manual-reservations.json"


def snapshot(c):
    return dict(c.execute("SELECT stage,count(*) FROM jobs GROUP BY stage").fetchall())


def publish(c, active, state, detail=""):
    summary = {
        "pid": os.getpid(),
        "state": state,
        "updated": stamp(),
        "epoch": time.time(),
        "active": list(active),
        "sections": snapshot(c),
        "detail": detail,
    }
    p = HEART.with_suffix(".tmp")
    p.write_text(json.dumps(summary, indent=2) + "\n")
    p.replace(HEART)


def kjv_context(data):
    c = connect()
    res = {}
    missing = []
    for x in data.get("arguments", []):
        if not isinstance(x, dict) or not isinstance(x.get("references"), list):
            continue
        for ref in x["references"]:
            try:
                b, ch, l, h, name = ref_info(ref)
            except (TypeError, ValueError):
                missing.append(str(ref))
                continue
            if ch == 0 or h == 999:
                missing.append(str(ref))
                continue
            for v, txt in c.execute(
                "SELECT verse,text FROM verses WHERE book_id=? AND chapter=? AND verse BETWEEN ? AND ? ORDER BY verse",
                (b, ch, l, h),
            ):
                res[(b, ch, v)] = name.split(":")[0] + ":" + str(v) + " " + txt
    c.close()
    body = []
    size = 0
    for line in res.values():
        size += len(line) + 1
        if size > 27000:
            missing.append("later verses omitted for length")
            break
        body.append(line)
    if missing:
        body.insert(
            0,
            "INCOMPLETE KJV excerpts. Do not assume omitted material was checked. Missing or general references include "
            + ", ".join(dict.fromkeys(missing))[:1200],
        )
    return "\n".join(body)


def run_one(row):
    sid = row["id"]
    lo = row["lo"]
    hi = row["hi"]
    if "digest" in row:
        source = connect()
        current = source.execute(
            "SELECT digest,title,preacher,stamp FROM sermons WHERE id=?", (sid,)
        ).fetchone()
        source.close()
        if (
            not current
            or any(row[k] != current[k] for k in ("title", "preacher", "digest"))
            or caption_path(sid).stat().st_mtime_ns != current["stamp"]
        ):
            raise model.WorkerError(
                "paused", "Source changed. Refresh the local index and replan before resuming."
            )
    lines = read_caption(caption_path(sid))
    portion = [s for a, b, s in lines if lo <= a < hi]
    if not any(re.search(r"[^\W\d_]", s) for s in portion):
        data = {
            "id": sid,
            "scope": "No lexical cues in this timed interval. No conclusion about the underlying speech is possible.",
            "arguments": [],
        }
        return ("gap", data, {}, lines, False)
    if row["stage"] == "queued":
        payload, usage = model.extract(
            row, lines, lo, hi, row["detail"][:300] if row["attempts"] else ""
        )
        return ("reader", payload, usage, lines, False)
    c = db()
    reader = c.execute(
        "SELECT payload FROM results WHERE sid=? AND lo=? AND phase='reader'", (sid, lo)
    ).fetchone()
    nearby = quality.near_edges(c, sid, lo, hi)
    c.close()
    data = json.loads(reader[0])
    result = review_once(row, lines, data, nearby)
    _, payload, usage, _, uncertain = result
    if not payload["audit"].get("label_findings") and (
        uncertain or validate(payload, row, lo, hi, lines)[1]
    ):
        # A second audit can repair bad evidence locators or isolate a truncated ending.
        # It must resolve the issue on the original evidence. Both audits are retained.
        again = {k: v for k, v in payload.items() if k != "audit"}
        again["previous_concern"] = payload["audit"]["assessment"]
        try:
            revised = review_once(row, lines, again, nearby)
        except (ValueError, TypeError, KeyError):
            return result
        revised[1]["audit"]["prior_review"] = payload
        revised[2]["prior_usage"] = usage
        return revised
    return result


def review_once(row, lines, data, nearby):
    sid = row["id"]
    lo = row["lo"]
    hi = row["hi"]

    draft = dict(data)
    valid, issues = validate(data, row, lo, hi, lines)
    draft["automatic_findings"] = issues
    draft["adjacent_entries"] = nearby
    draft["uncovered_markers"] = quality.check_leads(row, valid)
    draft["arguments"] = [dict(x, index=i) for i, x in enumerate(data["arguments"])]
    kjv = kjv_context(data)
    audit, usage = model.review(row, lines, lo, hi, draft, kjv)
    if audit["id"] != sid:
        raise ValueError("Wrong audit recording")
    remove = set(audit["remove"])
    if any(i < 0 or i >= len(data["arguments"]) for i in remove):
        raise ValueError("Invalid review indexes")
    items = [x for i, x in enumerate(data["arguments"]) if i not in remove] + audit[
        "replace_or_add"
    ]
    # Preserve the second reader's decisions separately for inspection.
    data["arguments"] = items
    data["audit"] = {k: audit[k] for k in ("assessment", "uncertain", "remove")}
    data["audit"]["added"] = len(audit["replace_or_add"])
    findings = audit.get("label_findings", [])
    if findings:
        ev = Evidence(lines)
        for finding in findings:
            try:
                at = timecode(finding["at"])
                if not lo <= at < hi:
                    raise ValueError("Locator outside target")
                finding["located"] = clock(ev.locate(finding["anchor"], at, at + 10))
            except (TypeError, ValueError, OverflowError):
                finding["located"] = "unconfirmed"
        data["audit"]["label_findings"] = findings
    data["audit"]["kjv_excerpt_incomplete"] = kjv.startswith("INCOMPLETE")
    return ("review", data, usage, lines, audit["uncertain"] or bool(findings))


def choose(c, busy, review, offset):
    held = {s[0] for s in busy}
    if RESERVE.exists():
        held.update(k for k, t in json.loads(RESERVE.read_text()).items() if t > time.time())
    args = list(held)
    clause = " AND j.sid NOT IN (" + ",".join(["?"] * len(args)) + ")" if args else ""
    where = "AND s.duration<400" if offset % 7 == 4 else ""
    # Keep one lane for short recordings. Interleave reviews, study sources, and the general catalog.
    desired = ("extracted", "queued") if review else ("queued", "extracted")
    for stage in desired:
        for extra in [where, ""] if where else [""]:
            order = "s.priority,j.sid,j.lo"
            if stage == "extracted":
                order = "j.updated,j.sid,j.lo"
            elif offset % 5 == 2:
                order = "j.sid,j.lo"
            sql = (
                """SELECT s.*,j.lo,j.hi,j.stage,j.attempts,j.detail FROM jobs j JOIN sources s ON s.id=j.sid
                  WHERE j.stage=? AND j.after<=? """
                + clause
                + " "
                + extra
                + " ORDER BY "
                + order
                + " LIMIT 1"
            )
            row = c.execute(sql, (stage, time.time(), *args)).fetchone()
            if row:
                x = dict(row)
                x["flags"] = json.loads(x["flags"])
                return x
    return None


def record(c, row, outcome):
    phase, data, usage, lines, uncertain = outcome
    sid = row["id"]
    lo = row["lo"]
    hi = row["hi"]
    if phase == "gap":
        with c:
            c.execute(
                "UPDATE jobs SET stage='gap',updated=?,detail=? WHERE sid=? AND lo=?",
                (stamp(), data["scope"], sid, lo),
            )
            event(c, sid, lo, "gap", data["scope"])
        return
    valid, issues = validate(data, row, lo, hi, lines)
    if phase == "reader":
        # The auditor sees the original submission, including every validation error.
        _, issues = store_result(c, sid, lo, phase, data, usage, lines, hold=bool(issues))

        return
    hold = bool(issues) or uncertain
    if not valid and len(" ".join(t for a, b, t in lines if lo <= a < hi).split()) > 550:
        hold = True
    duplicates = quality.collisions(c, sid, lo, hi, valid)
    if duplicates:
        hold = True
        issues.extend(duplicates)
    store_result(c, sid, lo, phase, data, usage, lines, hold=hold)
    if hold:
        with c:
            c.execute(
                "UPDATE jobs SET detail=? WHERE sid=? AND lo=?",
                (str(issues[:6]) if issues else data["audit"]["assessment"][:1200], sid, lo),
            )


def fail(c, row, kind, note):
    attempts = row["attempts"] + int(kind == "retry")
    stage = "held" if kind == "hold" or (kind == "retry" and attempts >= 3) else row["stage"]
    # Never switch accounts or providers when there is a usage limit.
    delay = min(1800, 60 * 2 ** min(4, attempts - 1)) if kind == "retry" else 0
    with c:
        c.execute(
            "UPDATE jobs SET stage=?,attempts=?,after=?,detail=?,updated=? WHERE sid=? AND lo=?",
            (stage, attempts, time.time() + delay, note[:500], stamp(), row["id"], row["lo"]),
        )
        if stage == "held":
            c.execute(
                "UPDATE arguments SET status='needs review' WHERE sid=? AND lo=?",
                (row["id"], row["lo"]),
            )
        event(c, row["id"], row["lo"], kind, note[:500])


def monitor(c, workers, limit):
    pool = ThreadPoolExecutor(workers)
    active = {}
    count = 0
    pause = ""
    until = 0
    next_report = 0
    errors = 0

    def draining(*_):
        nonlocal pause
        pause = "Stopped after finishing current sections."

    signal.signal(signal.SIGTERM, draining)
    signal.signal(signal.SIGINT, draining)
    if STOP.exists():
        STOP.unlink()
    while True:
        if STOP.exists():
            draining()
        if shutil.disk_usage(DIR).free < 4 * 1024**3:
            pause = "Low disk space. Resume once space is available."
        if limit and count >= limit:
            pause = "Requested batch size reached."
        if not pause and time.time() >= until:
            while len(active) < workers and (not limit or count < limit):
                task = choose(
                    c, [(r["id"], r["lo"]) for r in active.values()], count % 2 == 0, count
                )
                if not task:
                    break
                key = (task["id"], task["lo"])
                phase = "audit" if task["stage"] == "extracted" else "read"
                with c:
                    event(c, *key, "start", phase)
                print(stamp(), phase, *key, flush=True)
                active[pool.submit(run_one, task)] = task
                count += 1
        pending = c.execute(
            "SELECT count(*) FROM jobs WHERE stage IN ('queued','extracted')"
        ).fetchone()[0]
        if not active and (not pending or pause):
            break
        names = [
            {"id": r["id"], "lo": r["lo"], "hi": r["hi"], "phase": r["stage"]}
            for r in active.values()
        ]
        publish(
            c,
            names,
            "draining" if pause else "cooldown" if until > time.time() else "running",
            pause
            or (
                time.strftime("Retry after %H:%M UTC", time.gmtime(until))
                if until > time.time()
                else ""
            ),
        )
        if time.time() > next_report:
            try:
                from tools.claims.reader import report

                report(c)
            except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, ImportError) as e:
                print("Report generation error", type(e).__name__, str(e)[:100], flush=True)
            next_report = time.time() + 180
        if not active:
            time.sleep(10)
            continue
        done, _ = wait(active, timeout=10, return_when=FIRST_COMPLETED)
        for f in done:
            r = active.pop(f)
            try:
                outcome = f.result()
                record(c, r, outcome)
                errors = 0
                print(
                    stamp(), r["id"], r["lo"], outcome[0], len(outcome[1]["arguments"]), flush=True
                )
            except model.WorkerError as e:
                fail(c, r, e.status, str(e))
                errors += 1
                if e.status == "paused":
                    pause = str(e)
                if e.status == "quota":
                    until = time.time() + 3600
                if e.status == "retry" and errors >= workers * 2:
                    until = time.time() + 600
                print(stamp(), e.status, str(e), flush=True)
            except (OSError, sqlite3.Error) as e:
                pause = f"Local storage or file error at {r['id']}. Check the source and available disk space before resuming."
                print(stamp(), pause, str(e)[:200], flush=True)
            except (
                KeyError,
                ValueError,
                TypeError,
                IndexError,
                AttributeError,
                OverflowError,
            ) as e:
                fail(c, r, "retry", type(e).__name__ + ": " + str(e)[:220])
                errors += 1
                print(stamp(), r["id"], str(e)[:220], flush=True)
                if errors >= workers * 3:
                    pause = "Repeated validation errors. Review events before resuming."
    pool.shutdown()
    publish(c, [], "paused" if pause else "queue drained", pause)
    try:
        from tools.claims.reader import report

        report(c)
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, ImportError) as e:
        print("Report generation error", type(e).__name__, str(e)[:100], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=["plan", "background", "start", "pause", "import", "retry"]
    )
    parser.add_argument("files", nargs="*")
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=4)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    DIR.mkdir(exist_ok=True)
    if args.limit is not None and args.limit < 1:
        raise SystemExit("Batch size must be positive.")
    if args.action == "background":
        from tools.core import ROOT

        with LOCK.open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SystemExit("Queue is already running.")
        cmd = [
            sys.executable,
            "-u",
            "-m",
            "tools.claims.run",
            "start",
            "--workers",
            str(args.workers),
        ]
        if args.limit:
            cmd.extend(["--limit", str(args.limit)])
        with (DIR / "worker.log").open("a") as log:
            proc = subprocess.Popen(
                cmd,
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
            for _ in range(120):
                if proc.poll() is not None:
                    break
                if HEART.exists() and json.loads(HEART.read_text())["pid"] == proc.pid:
                    print("Background process", proc.pid, "•", DIR / "worker.log")
                    return
                time.sleep(0.1)
            if proc.poll() is not None and proc.returncode:
                raise SystemExit("Startup failed. See library/arguments/worker.log.")
            print("Process", proc.pid, "• check python3 bible.py argument-status")
        return
    if args.action == "pause":
        STOP.touch()
        print("Worker will drain active sections and pause.")
        return
    with LOCK.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Queue is running. Pause before modifying its plan.")
        c = db(True)
        if args.action == "plan":
            print("New sections", plan(c))
        if args.action == "import":
            for file in args.files:
                import_full(c, Path(file))
        if args.action == "retry":
            with c:
                for sid in args.files:
                    c.execute(
                        """UPDATE jobs SET stage=CASE WHEN EXISTS(
                      SELECT 1 FROM results r WHERE r.sid=jobs.sid AND r.lo=jobs.lo AND r.phase='reader')
                      THEN 'extracted' ELSE 'queued' END,attempts=0,after=0 WHERE sid=? AND stage='held'""",
                        (sid,),
                    )
        if args.action == "start":
            plan(c)
            monitor(c, args.workers, args.limit)
        c.close()


if __name__ == "__main__":
    main()
