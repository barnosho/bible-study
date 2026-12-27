"""Flag strong two-sided similarities in primary caption texts, without merging records."""

from __future__ import annotations

import csv
import heapq
import itertools
import re
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing
from zlib import crc32

from tools.core import ROOT, connect

N = 9
SAMPLE = 64
MIN_SHARED = 450
MIN_PERCENT = 78
MIN_QUARTER = 40
REPORT = ROOT / "arguments"
WORDS = re.compile(r"[^\W_]+")


def tokens(c, sid):
    # The passages table contains non-overlapping caption blocks in source order.
    text = " ".join(
        x[0] for x in c.execute("SELECT body FROM passages WHERE sermon=? ORDER BY id", (sid,))
    )
    text = unicodedata.normalize("NFKC", text).casefold().replace("’", "").replace("'", "")
    return WORDS.findall(text)


def windows(words):
    return zip(*(itertools.islice(words, i, None) for i in range(N)))


def sketch(words):
    # Hashes only nominate candidates. Final comparisons use whole tuples of words.
    seq = [word.encode("utf-8") for word in words]
    return heapq.nsmallest(SAMPLE, {crc32(b" ".join(p)) for p in windows(seq)})


def support(phrases, shared):
    n = len(phrases)
    return min(
        sum(x in shared for x in phrases[n * i // 4 : n * (i + 1) // 4])
        / (n * (i + 1) // 4 - n * i // 4)
        for i in range(4)
    )


def compare(left, right):
    a, b = list(windows(left)), list(windows(right))
    aset, bset = set(a), set(b)
    shared = aset & bset
    n = len(shared)
    if n < MIN_SHARED or 100 * n < MIN_PERCENT * max(len(aset), len(bset)):
        return None
    low = min(support(a, shared), support(b, shared))
    if low * 100 < MIN_QUARTER:
        return None
    return (
        len(left),
        len(right),
        len(aset),
        len(bset),
        n,
        f"{100 * n / len(aset):.2f}",
        f"{100 * n / len(bset):.2f}",
        f"{100 * low:.2f}",
    )


def audit(c):
    ids = [
        r[0]
        for r in c.execute("""SELECT id FROM sermons WHERE local=1
           AND coalesce(vtt_url,'')<>'' AND coalesce(excluded,'')=''
           AND coalesce(issue,'')='' AND coalesce(duplicate_of,'')='' ORDER BY id""")
    ]
    seen = defaultdict(list)
    candidates = []
    eligible = 0
    for i, sid in enumerate(ids, 1):
        words = tokens(c, sid)
        if len(words) < MIN_SHARED + N - 1:
            continue
        eligible += 1
        hits = Counter()
        for key in sketch(words):
            hits.update(seen[key])
            seen[key].append(sid)
        candidates.extend((k, sid) for k, count in sorted(hits.items()) if count >= 8)
        if i % 2000 == 0:
            print(f"{i:,} of {len(ids):,} texts", flush=True)
    del seen
    matches = []
    for left, right in sorted(candidates):
        result = compare(tokens(c, left), tokens(c, right))
        if result:
            matches.append((left, right, *result))
    return len(ids), eligible, len(candidates), matches


def main():
    with closing(connect()) as c:
        c.execute("BEGIN")
        total, eligible, candidates, matches = audit(c)
    involved = len({sid for pair in matches for sid in pair[:2]})
    with (REPORT / "shared-wording.tsv").open("w", encoding="utf-8", newline="") as f:
        out = csv.writer(f, delimiter="\t", lineterminator="\n")
        out.writerow(
            [
                "id",
                "candidate_id",
                "words_a",
                "words_b",
                "distinct_phrases_a",
                "distinct_phrases_b",
                "shared_distinct_phrases",
                "percent_a",
                "percent_b",
                "lowest_quarter_percent",
            ]
        )
        out.writerows(matches)
    text = f"""# Possible shared wording

[Review {len(matches):,} pairs](shared-wording.tsv) involving {involved:,} recording IDs. Two sermons may repeat a reading or outline, and separate copies of one sermon may have different captions. Verify each speaker, date and context before treating a pair as independent evidence. This review leaves every recording and attribution unchanged.

The audit read {total:,} usable primary caption texts. Exact copies already linked in the catalog are outside this comparison. Of the primary texts, {eligible:,} were long enough to contain {MIN_SHARED} distinct {N}-word phrases. The search compared {candidates:,} candidate pairs in full.

- Words come from caption blocks in sequence, independent of cue boundaries, capitalization and punctuation. Unicode text is normalized with NFKC and case folding. Apostrophes are removed before splitting on nonletters and nondigits.
- Candidates share at least eight of the {SAMPLE} smallest distinct CRC32 values for consecutive {N}-word phrases in each text. Sampling can miss pairs. Hashes alone cannot put a pair in the report.
- Full comparison requires {MIN_SHARED} or more distinct identical {N}-word phrases and at least {MIN_PERCENT}% of each text’s distinct phrases in common. Columns A and B follow the first and second IDs. The last column gives the lowest coverage across four consecutive quarters of each text, counting phrase occurrences. Every quarter must reach {MIN_QUARTER}%.
- These percentages measure wording overlap. They do not establish recording identity, who spoke, or agreement with a quoted position. Short excerpts and heavily edited versions may be absent.

Run `python3 -m tools.claims.overlap` in the Bible folder after rebuilding the local caption index. Read a recording with `python3 bible.py dossier ID`.
"""
    (REPORT / "OVERLAP.md").write_text(text, encoding="utf-8")
    print(total, eligible, candidates, len(matches), involved)


if __name__ == "__main__":
    main()
