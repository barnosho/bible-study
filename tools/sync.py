#!/usr/bin/env python3
"""Catalog All The Preaching's preaching and salvation collections and cache timed text.

Discovery uses the publisher's documented archive host and public video catalog.
Only caption files are transferred. Videos, audio, images and other categories are
not downloaded. The local search index handles duplicates with different names.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import random
import re
import sys
import threading
import time
import unicodedata
import zlib
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from difflib import SequenceMatcher
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

if not __package__:  # Also invoked directly as python3 tools/sync.py.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import quality
from tools.core import catalog, cues

LIB = Path(__file__).resolve().parents[1] / "library"
CAT = LIB / "catalog.jsonl"
WEB = LIB / "web.jsonl.gz"
BASE = "https://www.kjv1611only.com/video/"
API = "https://api.allthepreaching.com/api/videos"
PAGE = "https://allthepreaching.com/video/"
ROOTS = ("02preaching", "01salvation")
MEDIA = ("mp4", "webm", "mkv", "mp3", "m4a", "mov", "avi")
CAP = 10000  # the public directory listing can truncate here
LABELS = {
    "Pastor Anderson": "Pastor Steven Anderson",
    "Pastor Shelley": "Pastor Jonathan Shelley",
    "Pastor Mejia": "Pastor Bruce Mejia",
    "Pastor Thompson": "Pastor Aaron Thompson",
    "Pastor Awes": "Pastor Dillon Awes",
    "Pastor Reyes": "Pastor Enrique Reyes",
    "Pastor Jimenez": "Pastor Roger Jimenez",
    "Deacon Ressl": "Deacon Corbin Ressl",
    "Bro Stucky": "Bro. Matthew Stucky",
    "Bro Awes": "Bro. Dillon Awes",
    "Bro Segura": "Bro. Chris Segura",
    "Bro Naim": "Bro. Ben Naim",
    "02preaching": "Unattributed preaching",
    "01salvation": "Salvation resources",
}
MUSIC = re.compile(
    r"\b(hymns?|hymnals?|music|musical|choir|quartet|karaoke|concert|song|songs|singing|"
    r"vocal|instrumental|duet|solo|piano|guitar|acapella|a cappella|ear training class|"
    r"it.s just like his great love)\b",
    re.I,
)
KEY = re.compile(
    r"james 2\b|romans 4\b|eternal security|faith alone|faith without works|king james|the trinity|"
    r"the preservation|baptism|repentance|salvation by|local church|doctrine of|soul ?winning|"
    r"gospel|once saved|rapture|the deity|predestination|the holy spirit|ephesians 2\b|john 3\b",
    re.I,
)
gate = threading.Lock()
next_request = 0.0


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("wb") as f:
        f.write(data)
    tmp.replace(path)


def output(path, data):
    atomic(path, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode())


def jsonlines(records):
    return b"".join(
        (json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n").encode() for r in records
    )


def excluded(title):
    # The book of Song of Solomon is Scripture.
    text = re.sub(r"\bSong of Solomon\b", "", title, flags=re.I)
    return "possible music" if MUSIC.search(text) else None


class Direct(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def approved(url, listing, web):
    if web:
        return bool(re.fullmatch(re.escape(API) + r"\?limit=96&page=[1-9]\d*", url))
    if not any(url.startswith(BASE + root + "/") for root in ROOTS):
        return False
    path = unquote(url[len(BASE) :])
    if "\\" in path or ".." in path.split("/") or "?" in url or "#" in url:
        return False
    if listing:
        return path.endswith("/")
    return path.endswith(".vtt") and not excluded(path.rsplit("/", 1)[-1].replace("_", " "))


def fetch(url, listing=False, web=False):
    """Bound requests, redirects, file types and inflated size, including for cached URLs."""
    global next_request
    if not approved(url, listing, web):
        raise ValueError(f"not an approved archive path: {url}")
    limit = 32_000_000 if listing else 4_000_000
    req = Request(
        url,
        headers={
            "User-Agent": "PersonalBibleStudy/1.0 (caption archive sync)",
            "Accept": "application/json" if listing or web else "text/vtt, text/plain, */*",
            "Accept-Encoding": "gzip",
        },
    )
    for attempt in range(3):
        try:
            with gate:
                time.sleep(max(0, next_request - time.monotonic()))
                next_request = time.monotonic() + (0.50 if web else 0.09)
            with build_opener(Direct()).open(req, timeout=25) as f:
                if f.headers.get("Content-Encoding", "").lower() == "gzip":
                    data = gzip.GzipFile(fileobj=f).read(limit + 1)
                else:
                    data = f.read(limit + 1)
            if len(data) > limit:
                raise ValueError("response too large")
            return data
        except (OSError, EOFError, HTTPException, zlib.error) as e:
            code = getattr(e, "code", 0)
            if attempt == 2 or code in (403, 404, 410) or (web and code in (429, 500)):
                raise
            delay = 2 ** (attempt + 1) + random.random()
            if isinstance(e, HTTPError) and code in (429, 503):
                header = e.headers.get("Retry-After", "")
                delay = max(60, int(header) if header.isdigit() else 0)
                with gate:
                    next_request = max(next_request, time.monotonic() + delay)
            time.sleep(delay)


def doc_id(stem):
    return hashlib.sha256(stem.encode()).hexdigest()[:16]


def stem_for(url):
    """Only match the two approved subtrees on the archive's HTTPS hosts."""
    p = urlsplit(url or "")
    if p.scheme != "https" or p.netloc not in ("www.kjv1611only.com", "kjv1611only.com"):
        return
    if not p.path.startswith("/video/"):
        return
    path = unquote(p.path[7:])
    if path.split("/")[0] not in ROOTS:
        return
    if any(part in ("", ".", "..") for part in path.split("/")):
        return
    if re.search(r"[\x00-\x1f\\]", path):
        return
    return path.rsplit(".", 1)[0]


def clean_text(s):
    s = " ".join((s or "").split())
    if not s or s.lower() in ("null", "none", "unknown title", "unknown", "n/a"):
        return None
    return s


def webrow(raw):
    """Retain every applicable attribution, including conflicting listings for one path."""
    try:
        number = int(raw["id"])
    except (ValueError, TypeError, KeyError):
        return
    stem = stem_for(raw.get("vid_url"))
    if not stem or "/" not in stem:
        return
    # A legacy source title replaced Greek capital epsilon with a literal '?',
    # splitting the filename into a query. Preserve its site label on the exact
    # published archive path instead of creating a second, unusable record.
    if number == 9913775 and stem == "02preaching/Sermons_Pastor_Mejia/Hyperboles_In_The_Bible_":
        stem += "Εxplained"
    path = quote(stem, safe="/")
    sub = raw.get("subtitles_stream_url") or ""
    vtt = BASE + path + ".vtt" if sub.endswith(".vtt") and stem_for(sub) == stem else None
    ext = urlsplit(raw["vid_url"]).path.rsplit(".", 1)[-1]
    url = BASE + path + "." + ext if ext in MEDIA else None
    label = dict(
        preacher=raw.get("vid_preacher"),
        title=raw.get("vid_title"),
        name=raw.get("name"),
        date=(raw.get("date") or "")[:10] or None,
        page_url=PAGE + str(number),
        language=raw.get("language"),
        category=raw.get("search_category"),
        main_category=raw.get("main_category"),
    )
    return dict(id=doc_id(stem), stem=stem, label=label, caption=vtt, media=url)


def read_web():
    if not WEB.is_file():
        return {}
    with gzip.open(WEB, "rt", encoding="utf-8") as f:
        return {r["label"]["page_url"]: r for r in map(json.loads, f)}


def save_web(rows):
    atomic(WEB, gzip.compress(jsonlines(rows.values()), compresslevel=5, mtime=0))


def refresh_web(full):
    """Stop when the latest two pages are known. Checkpoint full scans across rate limits."""
    known = read_web()
    checkpoint = LIB / "metadata-progress.json"
    state = json.loads(checkpoint.read_text()) if checkpoint.is_file() else {}
    if state.get("retry_after", 0) > time.time():
        print("Using cached site labels during the service retry interval.", flush=True)
        return known, state
    seen = set(known)
    overlap = 0
    page = int(state.get("next_page") or 1)
    last = max(1, page)
    failed = list(state.get("failed_pages", [])) if page > 1 else []
    deep = full or page > 1 or not known
    retry = 0
    while page <= last:
        url = API + f"?limit=96&page={page}"
        try:
            response = json.loads(fetch(url, web=True))
            if int(response["pagination"]["page"]) != page:
                raise ValueError("unexpected page")
            last = int(response["pagination"]["totalPages"])
            records = [r for raw in response["videos"] if (r := webrow(raw))]
            for r in records:
                known[r["label"]["page_url"]] = r
            old = records and all(r["label"]["page_url"] in seen for r in records)
            overlap = overlap + 1 if old else 0
            if page % 10 == 1:
                print("Reading public metadata", page, "of", last, flush=True)
                save_web(known)
                output(checkpoint, dict(next_page=page, failed_pages=failed))
            if not deep and overlap >= 2:
                page = last + 1
                break
        except (OSError, ValueError, KeyError, TypeError, EOFError, HTTPException) as err:
            print("Metadata page", page, "unavailable:", err, flush=True)
            if getattr(err, "code", None) == 429:
                wait = err.headers.get("Retry-After", "")
                retry = int(time.time()) + (int(wait) if wait.isdigit() else 900) + 1
                print(
                    "Metadata requests paused. Next update will continue after",
                    datetime.fromtimestamp(retry, timezone.utc).isoformat(),
                    flush=True,
                )
                break
            failed.append(page)
            if getattr(err, "code", None) == 403 or len(failed) >= 4:
                break
        page += 1
    state = dict(
        updated=now(),
        failed_pages=failed,
        next_page=page if page <= last else None,
        retry_after=retry,
        cached_site_entries=len(known),
    )
    if known:
        save_web(known)
    output(checkpoint, state)
    return known, state


def folder_name(folder):
    label = re.sub(r"^(Sermons_|Sermon_Clips_)", "", folder.split("/")[-1]).strip("_|")
    if label.isdigit():
        label = folder.split("/")[-2] + " " + label
    label = label.replace("_", " ")
    return LABELS.get(label, label)


def base_row(stem, url, vtt_url=None, meta_url=None, size=0, modified=None):
    folder, name = stem.rsplit("/", 1)
    title = " ".join(name.replace("_", " ").split())
    return dict(
        id=doc_id(stem),
        folder=folder,
        title=title,
        preacher=folder_name(folder),
        url=url,
        vtt_url=vtt_url,
        meta_url=meta_url,
        size=size,
        modified=modified,
        excluded=excluded(title),
    )


def scan(folder):
    url = BASE + quote(folder, safe="/") + "/"
    listing = json.loads(fetch(url, listing=True))
    if not isinstance(listing, list):
        raise ValueError("unexpected listing")
    sub = []
    files = defaultdict(dict)
    for x in listing:
        name = x["name"].rstrip("/")
        if x.get("is_symlink") or name.startswith(".") or "/" in name or not name:
            continue
        if x["is_dir"]:
            if not excluded(name.replace("_", " ")):
                sub.append(folder + "/" + name)
        else:
            stem, _, ext = name.rpartition(".")
            if ext in ("json", "vtt", *MEDIA):
                files[stem][ext] = x
    rows = []
    for stem, items in files.items():

        def link(ext):
            return url + quote(items[ext]["name"], safe="") if ext in items else None

        media = next((link(e) for e in MEDIA if e in items), None)
        vtt = items.get("vtt", {})
        if vtt or media:
            rows.append(
                base_row(
                    folder + "/" + stem,
                    media,
                    link("vtt"),
                    link("json"),
                    vtt.get("size", 0),
                    vtt.get("mod_time"),
                )
            )
    return rows, sub, len(listing)


def compare_title(filename, title):
    """Match titles independently of punctuation, accents and date suffixes."""

    def words(value):
        value = unicodedata.normalize("NFKD", value.lower()).encode("ascii", "ignore").decode()
        value = re.sub(r"\b(?:0?\d|1[0-2]) [0-3]?\d 20\d\d$", "", value)
        return re.findall("[a-z0-9]+", value)

    left, right = words(filename), words(title)
    a, b = "".join(left), "".join(right)
    if not a or not b or a in {"cleanbasename", "basename", "untitled"}:
        return 0.6
    # Series with nearly identical wording can point to different chapters.
    prefix = r"^((?:[123] )?[a-z]+) (\d{1,3}[a-z]?)(?: |$)"
    m = re.match(prefix, " ".join(left))
    n = re.match(prefix, " ".join(right))
    if m and n and m[1] == n[1]:
        if m[2] != n[2]:
            return 0
        if min(len(left), len(right)) <= 3:
            return 1
    if a.startswith("pastor") and b.startswith("pastor") and len(left) == len(right) == 2:
        return int(a == b)
    if a == b or (min(len(a), len(b)) >= 5 and (a in b or b in a)):
        return 1
    overlap = len(set(left) & set(right)) / max(1, min(len(set(left)), len(set(right))))
    return max(overlap, SequenceMatcher(None, a, b).ratio())


def matching_speaker(preacher, other):
    if not other or not preacher:
        return False
    parts = other.lower().split("|")[0].strip().split()
    return bool(parts) and preacher.lower().split()[-1].strip(".") == parts[-1].strip(".")


def label_order(label, preacher, title):
    """Where pages share a file, prefer the matching title and then matching speaker."""
    name = clean_text(label.get("preacher"))
    text = clean_text(label.get("title")) or clean_text(label.get("name")) or ""
    score = compare_title(title, text)
    return (-int(score >= 0.7), -int(matching_speaker(preacher, name)), -score, label["page_url"])


def metadata(row, labels):
    source_url = row["vtt_url"] or row["url"] or row.get("candidate")
    filename = unquote(urlsplit(source_url).path.rsplit("/", 1)[-1]) if source_url else ""
    file_title = " ".join(filename.rsplit(".", 1)[0].replace("_", " ").split()) or row["title"]
    folder_label = folder_name(row["folder"])
    row.update(filename=filename, file_title=file_title, folder_label=folder_label)
    row.setdefault("url_source", "archive" if row["url"] else None)
    ordered = sorted(labels, key=lambda x: label_order(x, folder_label, file_title))
    row["site_labels"] = ordered
    top = ordered[0] if ordered else {}
    date = top.get("date") or ""
    if not re.fullmatch(r"(?:19[89]\d|20\d\d)-\d\d-\d\d", date):
        date = None
    language = clean_text(top.get("language"))
    preacher = (clean_text(top.get("preacher")) or folder_label).replace("_", " ")
    title = clean_text(top.get("title")) or clean_text(top.get("name")) or file_title
    if title == "Hyperboles In The Bible ?xplained" and file_title.endswith("Εxplained"):
        title = "Hyperboles in the Bible Explained"
    conflicts = []
    person = re.match(r"^(?:Deacon|Pastor|Bro\.?|Brother) ", folder_label)
    different_name = person and not matching_speaker(folder_label, preacher)
    if different_name:
        conflicts.append("speaker")
    difference = compare_title(file_title, title)
    if difference < 0.55:
        conflicts.append("title")
    if len(ordered) > 1 and len({(x["preacher"], x["title"]) for x in ordered}) > 1:
        conflicts.append("alternates")
    # Some website pages have the title and speaker of a different recording.
    # Exclude translations and ambiguous differences from automatic reassignment.
    same_language = (language or "en").lower() in ("en", "en-us")
    mismatch = difference < 0.55 and (different_name or same_language)
    source = "site" if top else "archive"
    if mismatch:
        source = "archive_conflict"
        date, language = None, None
        preacher, title = folder_label, file_title
    row.update(
        date=date,
        language=language,
        page_url=None if mismatch else top.get("page_url"),
        preacher=preacher,
        title=title,
        label_source=source,
        label_conflicts=conflicts,
    )
    row["excluded"] = excluded(file_title) or excluded(title)
    if any("music" in str(top.get(k) or "").lower() for k in ("category", "main_category")):
        row["excluded"] = "possible music"
    if row["vtt_url"] and row["size"] < 20 and not row["excluded"]:
        row["excluded"] = "empty caption file"


def merge_web(records, web, capped, previous, retry_missing=False):
    """A public video page can advertise subtitles that do not actually exist."""
    result = {r["id"]: r for r in records}
    # A truncated listing is not evidence that an old file was removed. It
    # can even stop between the media and caption files for one recording.
    for key, old in previous.items():
        if old["folder"] not in capped:
            continue
        if key not in result:
            result[key] = old.copy()
            continue
        row = result[key]
        if not row["vtt_url"] and old.get("vtt_url"):
            row.update(vtt_url=old["vtt_url"], size=old["size"], modified=old.get("modified"))
        if not row["url"] and old.get("url"):
            row.update(url=old["url"], url_source=old.get("url_source", "archive"))
        if not row["meta_url"]:
            row["meta_url"] = old.get("meta_url")
    labels = defaultdict(list)
    for w in web.values():
        key = w["id"]
        labels[key].append(w["label"])
        if key not in result:
            result[key] = base_row(w["stem"], None)
        row = result[key]
        if not row["url"] and w.get("media"):
            row["url"] = w["media"]
            row["url_source"] = "site"
        if not row["vtt_url"] and w.get("caption") and row["folder"] in capped:
            old = previous.get(key, {})
            if (
                old.get("candidate_issue") in ("HTTP 404", "missing timestamp cues")
                and not retry_missing
            ):
                row["candidate_issue"] = old["candidate_issue"]
            else:
                row["candidate"] = w["caption"]
    for row in result.values():
        metadata(row, labels[row["id"]])
    return sorted(result.values(), key=lambda x: (x["folder"], x["id"]))


def read_catalog():
    return list(catalog(CAT))


def persist(rows, stats):
    if not rows:
        raise SystemExit("No entries discovered")
    if len(set(r["id"] for r in rows)) != len(rows):
        raise SystemExit("Duplicate catalog ids")
    atomic(CAT, jsonlines(rows))
    stats.update(
        updated=now(),
        entries=len(rows),
        with_captions=sum(bool(r["vtt_url"]) for r in rows),
        without_captions=sum(not r["vtt_url"] for r in rows),
        with_metadata_links=sum(bool(r["meta_url"]) for r in rows),
        with_site_labels=sum(bool(r.get("site_labels")) for r in rows),
        archive_conflicts=sum(r.get("label_source") == "archive_conflict" for r in rows),
        with_multiple_site_labels=sum(len(r.get("site_labels", [])) > 1 for r in rows),
        pending_caption_checks=sum(bool(r.get("candidate") and not r["excluded"]) for r in rows),
        missing_advertised_captions=sum(bool(r.get("candidate_issue")) for r in rows),
        excluded_with_captions=sum(bool(r["vtt_url"] and r["excluded"]) for r in rows),
        empty_captions=sum(r["excluded"] == "empty caption file" for r in rows),
        bytes_to_sync=sum(r["size"] for r in rows if not r["excluded"]),
    )
    output(LIB / "inventory.json", stats)


def discover(workers=4, full=False):
    failed = {}
    seen = set()
    capped = set()
    previous = {r["id"]: r for r in read_catalog()}
    by_folder = defaultdict(list)
    for r in previous.values():
        by_folder[r["folder"]].append(r)
    todo = list(ROOTS)
    with ThreadPoolExecutor(workers) as pool:
        while todo:
            todo = [f for f in todo if f not in seen]
            jobs = {pool.submit(scan, f): f for f in todo}
            seen.update(todo)
            todo = []
            for job in as_completed(jobs):
                folder = jobs[job]
                try:
                    rows, sub, count = job.result()
                    by_folder[folder] = rows
                    todo.extend(sub)
                    if count >= CAP:
                        capped.add(folder)
                except (OSError, ValueError, TypeError, KeyError, HTTPException, EOFError) as err:
                    failed[folder] = str(err)
                    print("Failed listing", folder, str(err), flush=True)
    print("Read", len(seen) - len(failed), "directory listings.", flush=True)
    records = [r for f in sorted(by_folder) for r in by_folder[f]]
    web, state = refresh_web(full)
    records = merge_web(records, web, capped, previous, retry_missing=full)
    stats = dict(
        scanned=now(),
        folders_seen=len(seen),
        failed_listings=failed,
        retained_unseen_folders=sorted(set(by_folder) - seen),
        capped_folders=sorted(capped),
        metadata=state,
    )
    persist(records, stats)
    return records


def dest(row):
    uid = row["id"]
    if not re.fullmatch(r"[0-9a-f]{16}", uid):
        raise ValueError("bad id")
    return LIB / "captions" / uid[:2] / (uid + ".vtt.gz")


def validate(data):
    # Use the indexer's parser before replacing an existing cached caption.
    # A timestamp alone can describe an empty cue or a backwards interval.
    text = " ".join(body for _, _, body in cues(data.decode("utf-8-sig")))
    if not text:
        raise ValueError("missing timestamp cues")
    return text


def get_caption(row):
    path = dest(row)
    data = fetch(row.get("vtt_url") or row["candidate"])
    if row.get("vtt_url") and row["size"] is not None and len(data) != row["size"]:
        raise ValueError(f"caption length {len(data)} expected {row['size']}, refresh listing")
    text = validate(data)
    if path.is_file() and (problem := quality.issue(text)):
        # A placeholder with valid WebVTT timings can still fail indexing.
        try:
            with gzip.open(path, "rb") as f:
                previous = validate(f.read(4_000_001))
        except (gzip.BadGzipFile, EOFError, ValueError, zlib.error):
            pass  # The old file is already unusable.
        else:
            if not quality.issue(previous):
                raise ValueError(f"{problem}. Keeping the previous usable caption.")
    atomic(path, gzip.compress(data, compresslevel=4, mtime=0))
    return len(data)


def priority(row):
    main = row["folder"].startswith("02preaching/Sermons_Pastor_")
    clip = "Clips" in row["folder"]
    long = row["size"] > 23000
    core = KEY.search(row["title"])
    group = (
        0
        if row["title"] == "James 2 In Context"
        else 1
        if main and core and long
        else 2
        if core and long
        else 3
        if main and long
        else 4
        if not clip and long
        else 5
        if not clip
        else 6
    )
    return group, row["id"]


def cached(row, revisions, verify=False):
    """Check gzip's uncompressed size quickly. --verify also checks CRC, encoding and timestamps."""
    path = dest(row)
    if row["id"] in revisions and revisions[row["id"]] != row["modified"]:
        return False
    try:
        if verify or not row.get("vtt_url"):
            with gzip.open(path, "rb") as f:
                data = f.read(4_000_001)
            validate(data)
            if not row.get("vtt_url"):
                row["size"] = len(data)
            return len(data) == row["size"] and len(data) <= 4_000_000
        with path.open("rb") as f:
            if f.read(2) != b"\x1f\x8b":
                return False
            f.seek(-4, 2)
            return int.from_bytes(f.read(4), "little") == row["size"]
    except (OSError, EOFError, ValueError, zlib.error):
        return False


def batches(pool, jobs):
    # Bound the waiting queue so Ctrl-C leaves a resumable partial library.
    for offset in range(0, len(jobs), 64):
        group = {pool.submit(get_caption, r): r for r in jobs[offset : offset + 64]}
        for job in as_completed(group):
            yield group[job], job


def download(records, workers=4, verify=False):
    revfile = LIB / "caption-revisions.json"
    revisions = json.loads(revfile.read_text()) if revfile.exists() else {}
    inv = LIB / "inventory.json"
    stats = json.loads(inv.read_text()) if inv.exists() else {}
    eligible = [r for r in records if r["vtt_url"] and not r["excluded"]]
    candidates = [r for r in records if r.get("candidate") and not r["excluded"]]
    # A bad CRC can pass the quick footer-size check. Keep failed repairs
    # on the full verification path, even if a run stopped before fetching.
    progress = LIB / "progress.json"
    recheck = set()
    if progress.is_file() and not verify:
        try:
            previous = json.loads(progress.read_text())
            recheck.update(previous["failures"])
            recheck.update(previous.get("pending_verification", []))
        except (ValueError, KeyError, TypeError):
            verify = True
    pending = []
    pending_verification = {r["id"] for r in eligible if verify or r["id"] in recheck}
    local = total = counter = checked = 0
    failures = {}

    def report(finished=False):
        status = dict(
            updated=now(),
            pid=os.getpid(),
            eligible=len(eligible),
            attempted=counter,
            local=local,
            bytes_fetched=total,
            failures=failures,
            pending_verification=sorted(pending_verification),
            finished=finished,
            pending_caption_checks=len(candidates) - checked,
        )
        output(progress, status)
        print(
            f"{status['updated']} {local}/{len(eligible)} cached, {len(failures)} failures",
            flush=True,
        )

    if verify:
        # An interruption during the scan must also resume with full CRC checks.
        report()
    for row in eligible:
        if cached(row, revisions, row["id"] in pending_verification):
            revisions[row["id"]] = row["modified"]
            pending_verification.discard(row["id"])
            local += 1
        else:
            pending.append(row)
    print(
        f"{len(eligible)} eligible. Downloading {len(pending)} and checking "
        f"{len(candidates)} supplementary links. PID {os.getpid()}",
        flush=True,
    )
    report()
    try:
        with ThreadPoolExecutor(workers) as pool:
            for row, job in batches(pool, sorted(pending, key=priority)):
                counter += 1
                try:
                    total += job.result()
                    local += 1
                    revisions[row["id"]] = row["modified"]
                except (OSError, EOFError, ValueError, HTTPException, zlib.error) as e:
                    failures[row["id"]] = str(e)
                pending_verification.discard(row["id"])
                if counter % 100 == 0:
                    report()
            # Capped directory listings can omit real captions. Only expose links verified to work.
            todo = []
            for row in candidates:
                if cached(row, revisions):
                    row.update(vtt_url=row.pop("candidate"))
                    revisions[row["id"]] = row["modified"]
                    metadata(row, row["site_labels"])
                    eligible.append(row)
                    checked += 1
                    local += 1
                else:
                    todo.append(row)
            for row, job in batches(pool, todo):
                checked += 1
                counter += 1
                try:
                    size = job.result()
                    row.update(vtt_url=row.pop("candidate"), size=size)
                    revisions[row["id"]] = row["modified"]
                    row.pop("candidate_issue", None)
                    metadata(row, row["site_labels"])
                    eligible.append(row)
                    total += size
                    local += 1
                except (OSError, EOFError, ValueError, HTTPException, zlib.error) as err:
                    if getattr(err, "code", None) == 404 or str(err) == "missing timestamp cues":
                        row["candidate_issue"] = (
                            "HTTP 404"
                            if getattr(err, "code", None) == 404
                            else "missing timestamp cues"
                        )
                        row.pop("candidate")
                    else:
                        failures[row["id"]] = str(err)
                if checked % 100 == 0:
                    persist(records, stats)
                    report()
    finally:
        if candidates:
            persist(records, stats)
        atomic(revfile, json.dumps(revisions, separators=(",", ":")).encode())
    report(True)
    if failures:
        print(
            "Some captions could not be cached. See library/progress.json and retry with --resume."
        )


def main():
    import fcntl

    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--resume", action="store_true", help="reuse saved catalog and retry missing captions"
    )
    source.add_argument(
        "--full",
        action="store_true",
        help="refresh historical site labels and check old missing links",
    )
    parser.add_argument("--catalog-only", action="store_true", help="skip caption downloads")
    parser.add_argument("--verify", action="store_true", help="check and repair cached captions")
    parser.add_argument("--workers", type=int, choices=range(1, 7), default=4)
    args = parser.parse_args()
    LIB.mkdir(parents=True, exist_ok=True)
    with (LIB / ".sync.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another archive sync is running.")
        rows = read_catalog() if args.resume and CAT.exists() else discover(args.workers, args.full)
        if not args.catalog_only:
            download(rows, args.workers, args.verify)


if __name__ == "__main__":
    main()
