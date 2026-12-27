"""Audit possible replacements for gaps, without changing the catalog or index.

By default use the portable evidence table and current local caption catalog.
No network calls. Optional --from-capture rebuilds the table from original
directory listings, header observations and site measurements kept for the audit.
"""
from __future__ import annotations
import argparse
import csv
import gzip
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import unquote

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.core import ROOT, catalog, connect
from tools.sync import doc_id

TABLE = ROOT / "arguments" / "gap-evidence.tsv"
FIELDS = (
    "id candidate_id match gap indexed_id speaker title "
    "mp3_bytes candidate_mp3_bytes length_source candidate_length_source "
    "runtime_s candidate_runtime_s site_date candidate_site_date "
    "site_page candidate_site_page caution caption_check"
).split()
GENERIC = {"Unconfirmed speaker", "Multiple speakers"}
EQUAL = "equal_length"
CLOSE = "similar_length_and_runtime"


def normalize(title):
    # Some duplicate exports carry a trailing 13-digit upload timestamp.
    text = re.sub(r"(?:\s+|_)\d{13}$", "", title.lower())
    return re.sub("[^a-z0-9]", "", text)


def sources():
    rows = {r["id"]: r for r in catalog()}
    db = connect()
    try:
        index = {r["id"]: dict(r) for r in db.execute("SELECT * FROM sermons")}
    finally:
        db.close()
    # Other exclusions with a caption link are reported in COVERAGE.md.
    gaps = {k for k, r in rows.items() if not r["vtt_url"] or index[k]["issue"]}
    return rows, index, gaps


def titles(k, rows, index):
    return {normalize(text) for text in
            (rows[k]["file_title"], rows[k]["title"], index[k]["title"]) if text}


def classify(k, v, rows, index, a, b, d, e):
    """Length evidence is a lead only. Do not copy words between recordings."""
    if not v or not a or not b or index[k]["excluded"]:
        return None
    if not index[v]["local"] or index[v]["excluded"] or index[v]["issue"]:
        return None
    if index[k]["preacher"] in GENERIC or index[k]["preacher"] != index[v]["preacher"]:
        return None
    if not (titles(k, rows, index) & titles(v, rows, index)):
        return None
    if a == b:
        if normalize(rows[k]["file_title"]) != normalize(rows[v]["file_title"]):
            return None
        if rows[k]["date"] and rows[v]["date"] and rows[k]["date"] != rows[v]["date"]:
            return None
        return EQUAL
    if d and d == e and min(a, b) > 10_000_000 and abs(a - b) < 512:
        return CLOSE
    return None


def evidence(path):
    sizes = {}
    for filename in (path / "dir").glob("*.json.gz"):
        folder = unquote(filename.name[:-8])
        with gzip.open(filename, "rt", encoding="utf-8") as f:
            for entry in json.load(f):
                name = entry["name"]
                if name.endswith(".mp3") and not entry.get("is_symlink"):
                    key = doc_id(folder + "/" + name[:-4])
                    sizes[key] = (int(entry["size"]), "listing")
    for item in lines(path / "heads.jsonl"):
        if item["status"] == 200 and item.get("size"):
            sizes[item["id"]] = (int(item["size"]), "HEAD")
    results = {}
    for item in lines(path / "alternate.jsonl"):
        results[item["id"]] = {
            404: "not_found",
            200: "same_unusable_text" if item.get("same_text") else "no_timed_text",
        }.get(item["status"], "check_failed")
    times = json.loads((path / "runtime-seconds.json").read_text(encoding="utf-8"))
    return sizes, results, times


def lines(path):
    with path.open(encoding="utf-8") as f:
        yield from map(json.loads, f)


def rebuild(source, rows, index, gaps):
    sizes, results, times = evidence(source)
    usable = defaultdict(set)
    for k in rows:
        if index[k]["local"] and not index[k]["excluded"] and k in sizes:
            for title in titles(k, rows, index):
                usable[(title, index[k]["preacher"])].add(k)
    for k in sorted(gaps):
        r, s = rows[k], index[k]
        speaker = s["preacher"]
        gap = "unusable" if s["issue"] else "no_caption"
        decision = "excluded" if s["excluded"] else "unresolved"
        a, origin = sizes.get(k, (None, ""))
        options = set()
        for title in titles(k, rows, index):
            options.update(usable.get((title, speaker), set()))
        candidates = []
        for v in options:
            b = sizes[v][0]
            common = sorted(set(times.get(k, [])) & set(times.get(v, [])))
            runtime = common[0] if common else 0
            match = classify(k, v, rows, index, a, b, runtime, runtime)
            if match:
                candidates.append((match, index[v]["duplicate_of"] or v, v, common))
        unique = {item[1] for item in candidates}
        flags = []
        target = ref = runtime = ""
        if len(unique) == 1:
            # Prefer the searchable copy when its metadata also matches.
            decision, ref, target, runtimes = min(
                candidates, key=lambda x: (x[0] != EQUAL, x[1] != x[2], x[2]))
            if decision == CLOSE:
                runtime = str(runtimes[0])
                flags.append("review lengths")
                if not rows[k]["date"] or rows[k]["date"] != rows[target]["date"]:
                    flags.append("site dates differ or unavailable")
            if target != ref:
                flags.append("candidate has an indexed duplicate")
        elif len(unique) > 1:
            flags.append("multiple distinct candidates")
        if s["issue"]:
            flags.append(s["issue"])
        if s["excluded"]:
            flags.append(s["excluded"])
        check = results.get(k)
        if not check:
            if s["excluded"]:
                check = "excluded"
            elif s["issue"]:
                check = "original_unusable"
            elif r.get("candidate_issue"):
                check = "previously_unavailable"
            else:
                check = "no_published_alternative"
        other = rows.get(target, {})
        b, other_origin = sizes.get(target, (None, ""))
        yield dict(id=k, candidate_id=target, match=decision, gap=gap, indexed_id=ref,
                   speaker=speaker, title=s["title"], caption_check=check,
                   mp3_bytes=a or "", candidate_mp3_bytes=b or "", length_source=origin,
                   candidate_length_source=other_origin, runtime_s=runtime, candidate_runtime_s=runtime,
                   site_date=r["date"] or "", candidate_site_date=other.get("date") or "",
                   site_page=r["page_url"] or "", candidate_site_page=other.get("page_url") or "",
                   caution=" / ".join(flags))


def audit(data, rows, index, gaps):
    if len(data) != len(gaps) or {r["id"] for r in data} != gaps:
        raise ValueError("The live catalog gaps differ from this snapshot.")
    totals = Counter()
    for r in data:
        k, v = r["id"], r["candidate_id"]
        s = index[k]
        if r["speaker"] != s["preacher"] or r["title"] != s["title"]:
            raise ValueError(f"{k} label changed since the audit")
        if r["gap"] != ("unusable" if s["issue"] else "no_caption"):
            raise ValueError(f"{k} changed caption status")
        if v:
            a, b, d, e = (int(r[field] or 0) for field in
                          ("mp3_bytes", "candidate_mp3_bytes", "runtime_s", "candidate_runtime_s"))
            match = classify(k, v, rows, index, a, b, d, e)
            if not match or match != r["match"]:
                raise ValueError(f"{k} no longer meets the metadata criteria")
            ref = index[v]["duplicate_of"] or v
            if ref != r["indexed_id"] or not index[ref]["local"] or index[ref]["excluded"]:
                raise ValueError(f"{k} indexed copy changed")
            if index[v]["digest"] != index[ref]["digest"]:
                raise ValueError(f"{v} and {ref} have different caption text")
        elif r["match"] != ("excluded" if s["excluded"] else "unresolved"):
            raise ValueError(f"{k} has inconsistent status")
        totals[r["gap"], r["match"]] += 1
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--id", help="show evidence for a gap or candidate ID prefix")
    parser.add_argument("--from-capture", type=Path, help="directory with metadata observations")
    parser.add_argument("--write", action="store_true", help="replace evidence TSV from capture")
    parser.add_argument("--table", type=Path, default=TABLE)
    args = parser.parse_args()
    if args.write and not args.from_capture:
        parser.error("--write requires --from-capture")
    rows, index, gaps = sources()
    if args.from_capture:
        data = list(rebuild(args.from_capture, rows, index, gaps))
    else:
        with args.table.open(encoding="utf-8", newline="") as f:
            data = list(csv.DictReader(f, delimiter="\t"))
    totals = audit(data, rows, index, gaps)
    if args.write:
        temp = args.table.with_suffix(".tsv.tmp")
        with temp.open("w", encoding="utf-8", newline="") as f:
            out = csv.DictWriter(f, fieldnames=FIELDS, delimiter="\t", lineterminator="\n")
            out.writeheader()
            out.writerows(data)
        temp.replace(args.table)
    if args.id:
        if not re.fullmatch(r"[a-f0-9]{4,16}", args.id):
            parser.error("Use a 4–16 character lowercase hexadecimal ID or prefix")
        hits = [r for r in data if any(r[x].startswith(args.id) for x in
                                     ("id", "candidate_id", "indexed_id"))]
        if not hits:
            raise SystemExit("No entries match this prefix in the gap audit.")
        print(json.dumps(hits, ensure_ascii=False, indent=2))
    else:
        print("Gap audit", len(data))
        for (gap, match), count in sorted(totals.items()):
            print(gap, match, count)
        print("A possible copy does not establish the missing recording's contents.")


if __name__ == "__main__":
    main()
