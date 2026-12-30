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
from contextlib import closing
from pathlib import Path

from tools.claims import engine, model, quality
from tools.claims.store import (
    DIR,
    Evidence,
    db,
    event,
    import_full,
    plan,
    ref_info,
    review_requires_hold,
    source_revision,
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


def publish(c, active, state, detail="", target=None):
    summary = {
        "pid": os.getpid(),
        "target": target,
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


def check_source(row):
    if "digest" not in row:
        return
    sid = row["id"]
    with closing(connect()) as source:
        current = source.execute("SELECT * FROM sermons WHERE id=?", (sid,)).fetchone()
    if (
        not current
        or any(row[k] != current[k] for k in ("title", "preacher", "digest"))
        or caption_path(sid).stat().st_mtime_ns != current["stamp"]
        or ("revision" in row and source_revision(current, row)[1] != row["revision"])
    ):
        raise model.WorkerError(
            "paused", "Source changed. Refresh the local index and replan before resuming."
        )


def run_one(row):
    check_source(row)
    sid = row["id"]
    lo = row["lo"]
    hi = row["hi"]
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
    if reader is None:
        raise model.WorkerError("paused", f"Missing reader payload for {sid} at {lo}")
    data = json.loads(reader[0])
    return review_once(row, lines, data, nearby)


def review_once(row, lines, data, nearby):
    sid = row["id"]
    lo = row["lo"]
    hi = row["hi"]

    draft = dict(data)
    valid, issues = validate(data, row, lo, hi, lines)
    draft["automatic_findings"] = issues
    draft["adjacent_entries"] = nearby
    draft["uncovered_markers"] = quality.check_leads(row, valid, lines)
    draft["arguments"] = [dict(x, index=i) for i, x in enumerate(data["arguments"])]
    kjv = kjv_context(data)
    audit, usage = model.review(row, lines, lo, hi, draft, kjv)
    if audit["id"] != sid:
        raise ValueError("Wrong audit recording")
    uncertain = review_requires_hold(audit)
    if not isinstance(audit.get("remove"), list) or any(
        type(i) is not int or not 0 <= i < len(data["arguments"]) for i in audit["remove"]
    ):
        raise ValueError("Invalid review indexes")
    remove = set(audit["remove"])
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
    return ("review", data, usage, lines, uncertain)


def pending(c):
    """Include delayed and reserved work, but only first readings that choose can dispatch."""
    return c.execute(
        """SELECT 1 FROM jobs j JOIN sources s ON s.id=j.sid
           WHERE j.stage='extracted' OR (j.stage='queued' AND (
               NOT EXISTS (SELECT 1 FROM focus)
               OR EXISTS (SELECT 1 FROM focus f
                          WHERE f.sid=j.sid AND f.lo=j.lo AND f.revision=s.revision)
           )) LIMIT 1"""
    ).fetchone() is not None


def choose(c, busy, review, offset):
    held = {s[0] for s in busy}
    if RESERVE.exists():
        try:
            held.update(k for k, t in json.loads(RESERVE.read_text()).items() if t > time.time())
        except (ValueError, TypeError, AttributeError, OSError) as exc:
            raise ValueError("Check manual reservations.") from exc
    args = list(held)
    clause = " AND j.sid NOT IN (" + ",".join(["?"] * len(args)) + ")" if args else ""
    where = "AND s.duration<400" if offset % 7 == 4 else ""
    # Keep one lane for short recordings. Interleave reviews, study sources, and the general catalog.
    desired = ("extracted", "queued") if review else ("queued", "extracted")
    focused = c.execute("SELECT 1 FROM focus LIMIT 1").fetchone()
    for stage in desired:
        if focused and stage == "queued":
            # Interleave the high-coverage choices with required study and attribution work.
            preferred = " AND f.reason='additional combinations'" if offset % 5 else ""
            for extra in [preferred, ""] if preferred else [""]:
                row = c.execute(
                    """SELECT s.*,j.lo,j.hi,j.stage,j.attempts,j.detail FROM focus f
                    CROSS JOIN jobs j ON j.sid=f.sid AND j.lo=f.lo
                    CROSS JOIN sources s ON s.id=j.sid AND s.revision=f.revision
                    WHERE j.stage='queued' AND j.after<=? """
                    + clause
                    + extra
                    + " ORDER BY f.rank LIMIT 1",
                    (time.time(), *args),
                ).fetchone()
                if row:
                    return dict(row, flags=json.loads(row["flags"]))
            continue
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


def routine_service(row, data, lines):
    """Only skip a repeat when the reading and the caption scan agree."""
    return bool(
        re.search(
            r"\b(hymns?|singing|songs?|announcements?|service logistics|prayers?|scripture reading|bible reading)\b",
            data["scope"],
            re.I,
        )
    ) and not quality.check_leads(row, [], lines)


def needs_audit(row, data, valid, issues, lines):
    # All arguments must first pass local validation. Audit high-risk sections and a stable sample.
    if issues or row.get("flags") or row.get("kind") in ("discussion", "event"):
        return True
    if row.get("preacher") in ("Unconfirmed speaker", "Multiple speakers"):
        return True
    if any(x[3]["speaker"] and x[3]["speaker"] != row.get("preacher") for x in valid):
        return True
    if re.search(
        r"wrong (?:title|speaker)|mislabel|mismatch|misattribut|unidentified speaker|different (?:preacher|speaker)|contradicts the title|speaker is unclear|uncertain (?:attribution|speaker)|multiple speakers|attribution is uncertain",
        data["scope"],
        re.I,
    ):
        return True
    if any(
        re.search(
            r"unclear who|speaker (?:change|unclear)|ambiguous voice|cannot determine|negation|uncertain whether",
            x[3]["caution"],
            re.I,
        )
        for x in valid
    ):
        return True
    if row.get("priority", 2) < 2 or (int(row["id"][:8], 16) + row["lo"] // 1500) % 25 == 0:
        return True
    if not valid:
        return not routine_service(row, data, lines)
    return (
        len(valid) <= 2
        and sum(len(t.split()) for a, b, t in lines if row["lo"] <= a < row["hi"]) > 750
    )


def record(c, row, outcome):
    # A model call can outlive a caption refresh or a rebuild of the study index.
    check_source(row)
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
        audit = needs_audit(row, data, valid, issues, lines)
        if not audit and quality.collisions(c, sid, lo, hi, valid):
            audit = True
        store_result(c, sid, lo, phase, data, usage, lines, hold=bool(issues), indexed=not audit)
        return
    findings = data["audit"].get("label_findings", [])
    if (
        findings
        and row.get("kind") == "recording"
        and all(
            f["field"] == "kind"
            and f["proposed"].lower() in ("sermon", "recording", "sermon recording", "full sermon")
            for f in findings
        )
    ):
        data["audit"]["resolved"] = data["audit"].pop("label_findings")
        uncertain = data["audit"]["uncertain"]
    hold = bool(issues) or uncertain
    if (
        not valid
        and not routine_service(row, data, lines)
        and sum(len(t.split()) for a, b, t in lines if lo <= a < hi) > 550
    ):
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


def pressure(pid):
    """Bound the load on this Mac, including the shared worker's resident memory."""
    try:
        stats = subprocess.run(
            ["ps", "-p", str(pid), "-o", "rss="],
            capture_output=True,
            timeout=3,
            text=True,
            check=True,
        )
        resident = int(stats.stdout.strip()) // 1024
        if sys.platform == "darwin":
            state = subprocess.run(
                ["sysctl", "-n", "kern.memorystatus_vm_pressure_level"],
                capture_output=True,
                text=True,
                timeout=3,
                check=True,
            )
            if int(state.stdout.strip()) != 1:
                return True, resident
        return resident > 3800, resident
    except (OSError, ValueError, subprocess.SubprocessError):
        return True, 0


def monitor(c, workers, limit):
    pool = ThreadPoolExecutor(workers)
    active = {}
    count = 0
    target = min(workers, 32)
    ceiling = workers
    pause = ""
    until = 0
    errors = 0
    next_report = next_check = next_pressure = 0
    successes = 0
    last_raise = 0
    gap = 0
    retiring = False
    check_delay = 60

    def draining(*_):
        nonlocal pause
        pause = "Stopped after finishing current sections."

    signal.signal(signal.SIGTERM, draining)
    signal.signal(signal.SIGINT, draining)
    STOP.unlink(missing_ok=True)
    while True:
        now = time.time()
        if STOP.exists():
            draining()
        if shutil.disk_usage(DIR).free < 4 * 1024**3:
            pause = "Low disk space. Resume once space is available."
        if limit and count >= limit:
            pause = "Requested batch size reached."
        if not active and (pause or not pending(c)):
            break
        if not active and retiring:
            if model.SHARED:
                model.SHARED.close()
            model.SHARED = None
            retiring = False
        if not pause and now >= until and not retiring:
            try:
                if not model.SHARED:
                    model.SHARED = engine.Engine()
                    next_check = now + 120
                    last_raise = now
                    target = min(32, ceiling)
                    successes = 0
                if model.SHARED.closed:
                    raise model.WorkerError("restart", "Shared process ended.")
                if model.SHARED.blocked:
                    raise model.WorkerError("quota", "Ordinary usage limit reached.")
                if now >= next_check:
                    model.SHARED.check()
                    check_delay = 60
                    next_check = time.time() + 120
                    print(stamp(), "account check passed", flush=True)
                if now >= next_pressure:
                    stressed, rss = pressure(model.SHARED.proc.pid)
                    print(
                        stamp(),
                        "capacity",
                        target,
                        "active",
                        len(active),
                        "resident MB",
                        rss,
                        "usage percent",
                        model.SHARED.used,
                        flush=True,
                    )
                    next_pressure = now + 15
                    if stressed:
                        target = max(1, target // 2)
                        ceiling = min(ceiling, max(8, target))
                        successes = 0
                        last_raise = now
                        until = now + 20
                        if rss > 3800:
                            retiring = True
                    elif (
                        now - last_raise >= 15
                        and successes >= max(4, target // 10)
                        and target < ceiling
                    ):
                        target = min(ceiling, target + min(target, 24))
                        last_raise = now
                        successes = 0
                        print(stamp(), "target increased to", target, flush=True)
                # Spread launches across time even when many sections finish together.
                if now >= until and now >= gap and len(active) < target and not retiring:
                    task = choose(
                        c, [(r["id"], r["lo"]) for r in active.values()], count % 3 == 0, count
                    )
                    if task:
                        phase = "audit" if task["stage"] == "extracted" else "read"
                        with c:
                            event(c, task["id"], task["lo"], "start", phase)
                        print(stamp(), phase, task["id"], task["lo"], flush=True)
                        active[pool.submit(run_one, task)] = task
                        count += 1
                        gap = now + 0.32
                    else:
                        gap = now + 4
            except model.WorkerError as exc:
                if exc.status == "paused":
                    pause = str(exc)
                elif exc.status == "account_check":
                    # Do not dispatch until a fresh check succeeds. Keep accepting finished work.
                    until = time.time() + check_delay
                    next_check = until
                    check_delay = min(check_delay * 2, 900)
                    target = max(1, target // 2)
                    last_raise, successes = until, 0
                else:
                    if exc.status == "throttle":
                        target = max(1, target // 2)
                        ceiling = min(ceiling, target)
                    until = max(until, now + (3600 if exc.status == "quota" else 60))
                    retiring = True
                print(stamp(), exc.status, str(exc), flush=True)
            except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
                pause = "Dispatch stopped. " + str(exc)[:155]
        if now >= next_report or now >= getattr(monitor, "beat", 0):
            names = [
                dict(id=r["id"], lo=r["lo"], hi=r["hi"], phase=r["stage"]) for r in active.values()
            ]
            state = "draining" if pause else "cooldown" if now < until else "running"
            publish(
                c,
                names,
                state,
                pause
                or (
                    time.strftime("Retry after %H:%M UTC", time.gmtime(until))
                    if now < until
                    else ""
                ),
                target,
            )
            monitor.beat = now + 5
        if now >= next_report:
            try:
                from tools.claims.reader import report

                report(c)
            except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, ImportError) as exc:
                print("Report generation error", str(exc)[:125], flush=True)
            next_report = now + 180
        timeout = (
            min(5, max(0.05, gap - time.time()))
            if not pause and time.time() >= until and len(active) < target and not retiring
            else 4
        )
        if not active:
            time.sleep(timeout)
            continue
        done, _ = wait(active, timeout=timeout, return_when=FIRST_COMPLETED)
        for f in done:
            r = active.pop(f)
            try:
                outcome = f.result()
                if (
                    c.execute("SELECT revision FROM sources WHERE id=?", (r["id"],)).fetchone()[0]
                    != r["revision"]
                ):
                    raise model.WorkerError("paused", "Source revision changed before commit.")
                record(c, r, outcome)
                errors = 0
                successes += 1
                print(
                    stamp(), r["id"], r["lo"], outcome[0], len(outcome[1]["arguments"]), flush=True
                )
            except model.WorkerError as exc:
                kind = exc.status
                fail(c, r, kind, str(exc))
                if kind == "paused":
                    pause = str(exc)
                if kind == "quota":
                    until = max(until, time.time() + 3600)
                    retiring = True
                if kind in ("throttle", "restart"):
                    if kind == "restart":
                        retiring = True
                    if until <= time.time():
                        target = max(1, target // 2)
                        ceiling = min(ceiling, max(4, target))
                        last_raise = time.time()
                        successes = 0
                    until = max(until, time.time() + 60)
                if kind == "retry":
                    errors += 1
                    if errors >= 4:
                        until = max(until, time.time() + 240)
                        retiring = True
                print(stamp(), kind, str(exc), flush=True)
            except (OSError, sqlite3.Error, SystemExit) as exc:
                pause = (
                    f"Local storage or source error at {r['id']}. Check the index and disk space."
                )
                print(stamp(), pause, str(exc)[:200], flush=True)
            except (
                KeyError,
                ValueError,
                TypeError,
                IndexError,
                AttributeError,
                OverflowError,
            ) as exc:
                fail(c, r, "retry", type(exc).__name__ + ": " + str(exc)[:220])
                errors += 1
                print(stamp(), r["id"], str(exc)[:220], flush=True)
                if errors >= 5:
                    pause = "Repeated validation errors. Review events before resuming."
    pool.shutdown()
    if model.SHARED:
        model.SHARED.close()
    model.SHARED = None
    publish(c, [], "paused" if pause else "queue drained", pause, 0)
    from tools.claims.reader import report

    report(c)


def retry(c, recordings):
    with c:
        c.executemany(
            """UPDATE jobs SET stage=CASE WHEN EXISTS(
               SELECT 1 FROM results r WHERE r.sid=jobs.sid AND r.lo=jobs.lo AND r.phase='reader')
               THEN 'extracted' ELSE 'queued' END,attempts=0,after=0
               WHERE sid=? AND stage='held'""",
            ((sid,) for sid in recordings),
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=["plan", "background", "start", "pause", "import", "retry"]
    )
    parser.add_argument("files", nargs="*")
    parser.add_argument(
        "--workers",
        type=int,
        choices=range(1, 257),
        default=80,
        metavar="1-256",
        help="Upper bound. The queue ramps gradually.",
    )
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
            retry(c, args.files)
        if args.action == "start":
            plan(c)
            monitor(c, args.workers, args.limit)
        c.close()


if __name__ == "__main__":
    main()
