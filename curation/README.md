# How to trust a label

A recording has a stable local ID derived from its archive path. The file, the website listing and the project’s preferred label can differ. The database shows the preferred label. To see the comparison, ask Codex “Why is this recording labeled that way?” or run the commands below.

```sh
python3 bible.py label 5814a8da1455a104
python3 bible.py context 5814a8da1455a104 01:05 01:28
python3 bible.py review
```

The archive filename for that recording refers to stealing. The speaker instead announces *The Sin of Stupidity* twice and starts to discuss knowledge and instruction. The preferred title follows that announcement. Another example is [Acts 12:4](../scripture/kjv.tsv). The file with ID `2eb1f7e919d026e4` says Acts 7. At 00:31 the preacher directs listeners to Acts 12 for the word “Easter”.

Browse [reviewed recordings](DECISIONS.md) for original and preferred labels with timestamp links. See [recordings for review](REVIEW.md) for the remaining uncertainties.

## Evidence and limits

- Keep the raw path, original title, site alternatives and source URLs in `library/catalog.jsonl`. A site date describes the listing and can differ from the date preached.
- Standardize names across offices, initials and spelling variants where identity is clear. Event years belong to the conference. A channel can host another preacher. Keep multiple or unconfirmed speakers distinct.
- Check for an announced title, an introduction, an explanation of the passage and the sustained subject. A quotation, a reference to another person, an opening prayer or a caption homophone can mislead. Read enough on either side to test the assignment.
- The automated pass compares opening cues and later title announcements with the source labels. Long recordings with unusually little text or no substantial later cues get a partial-transcript warning. A record without a flag may still rely on the archive alone. The coverage report distinguishes checked openings from individual decisions. Recordings with missing or unusable text cannot establish a view.
- A doctrinal subject is a search lead. Cite the passage where the preacher endorses or rejects a claim before attributing it. Only the owner can establish a personal belief.

## Corrections that survive an update

Use [overrides.json](overrides.json) for a clear content-based correction. Key it by the 16-character ID. Record the corrected `title`, `preacher` or `kind`, an `at` time, a short exact `evidence` cue and a `basis` explaining the decision. A reviewed record can keep the original label. Use `dismiss` only for a specific resolved flag. Check the original audio at the source if a critical caption is doubtful.

Run `python3 bible.py index` and inspect the resulting label. Each correction is tested against its cue near the timestamp. If the underlying recording changes, review the evidence before reapplying a label. The original source is preserved. Keep unresolved cases in the review list until the evidence improves.

The generated `library/labels.jsonl` records the resulting labels and their basis. `library/review.jsonl` contains unresolved records. [Topic definitions](topics.tsv) group terms and KJV references for discovery. The study notes and personal convictions remain separate.

The [reviewed passage links](links.tsv) connect individual KJV verses to checked sermon moments. These lead the results from `python3 bible.py verse`, including for short verses that cannot match eight consecutive words.
