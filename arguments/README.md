# Sermon arguments

[Selected sections](SELECTION.md) · [Caption gaps](GAPS.md) · [Back to Bible](../README.md)

Ask a Bible question in this project. For example, “Why does James call Abraham justified by works? Trace the reasoning from the sermon, then test it against Romans 4.” The study instructions direct Codex to read the KJV, follow the preacher's argument and check the original captions. Your [convictions](../personal/convictions.md) stay separate.

## What the index covers

The [selection](SELECTION.md) keeps earlier work and prioritizes **8,371** of the sections that remained. It aims to cover combinations of preacher, KJV chapter and nearby wording that signals reasoning, including cases with no such marker. Recording priority and flags also affect selection. Sermons before 2017 remain eligible.

The **22,659 deferred sections** remain fully searchable in the captions. Use `search`, `verse`, `context` and `leads` for focused questions. The same passage and wording can support different arguments, so a missing entry cannot rule out a teaching.

## Read four examples

| Recording | What to look for |
|---|---|
| [Steven Anderson · James 2 In Context](readings/james-2.md) | The reported objection about faith without works and the response at 17:06–17:34. The last cue cuts off mid-sentence. |
| [Bruce Mejia · Universal Church Vs The Body Of Christ](readings/body-of-christ.md) | How he connects Ephesians 4 to the assembly and how he answers alternative interpretations. |
| [Dillon Awes · Biblical Baptism](readings/biblical-baptism.md) | Why he appeals to the account of the Ethiopian in Acts 8 at 04:27 and how he handles objections about baptism in Jesus’ name. |
| [Jonathan Shelley · Why Water Baptism](readings/why-water-baptism.md) | How he distinguishes the mode of baptism at 06:25 from the prior condition of faith at 07:13. |

These are snapshots of readings with two passes done. With the local argument database installed, run `python3 bible.py argument-report` to generate `arguments/PROGRESS.md`. It links to the latest notes for selected recordings, coverage by recording and intervals without caption words. Search the database for all others. A checked passage can be useful while the rest of the sermon is still in progress.

**Speaker correction** · [The King James Bible](readings/dual-service.md) contains more than one service. The Jonathan Shelley attribution applies to the English sermon. The later messages have unidentified speakers.

## Read an entry

Every entry identifies a recording, time span, matching cue, speaker or reported voice, topic, role, proposition, grounds, reasoning and any supporting references. It separates objections and replies and records cautions where the caption or interpretation needs qualification. Some statements are assertions with no reason supplied. The entry should say so.

| Role | Meaning |
|---|---|
| Teaching | A position the speaker advances |
| Interpretation | The meaning the speaker assigns to a passage |
| Application | A practical conclusion the speaker draws |
| Objection | A challenge or reported position. Check whose view it is. |
| Rebuttal | An answer to a challenge |
| Qualification | A restriction, condition or distinction that limits a claim |

Higher-risk sections and a sample of other selected sections receive an independent second reading. When the reader finds only service material such as hymns or announcements and the caption scan finds no reasoning cues, an unflagged section can be indexed with zero arguments. The status shows how far each argument has been checked.

The worker scans the current captions for reasoning cues when deciding whether to skip a second reading. It checks the source revision before reading and again before saving. Changing cue times can pause a job even if every word stayed the same. A completed review needs both saved readings and a resolved decision on any label findings.

| Status | Meaning |
|---|---|
| Anchored | Automated checks verified the time span, matching caption words and validity of any KJV reference ranges. The section appears as `indexed` in the queue. |
| Checked | The entry also passed an independent second model reading. |
| Draft | The second reading is pending. |
| Needs review | A validation or interpretation issue remains. See `library/arguments/held.tsv` in the local report. |

**Always read the surrounding captions and cited KJV text before attributing a teaching.** A matching phrase locates the discussion. A valid reference locates a passage. Neither establishes that the paraphrase captures the speaker’s meaning or that the passage supports it. Even a checked section can omit an argument.

An archive label identifies the recording. A voice can be a guest, a critic in an embedded clip or a person the preacher quotes. For instance, [Anderson introduces a response at 00:03](https://www.kjv1611only.com/video/02preaching/Sermons_Pastor_Anderson/DEBUNKED_Errors_King_James_Bible.mp4#t=3). The original title belongs to the video he answers. [Corrections](../curation/DECISIONS.md) preserve the source labels. Check new findings in `library/arguments/label-findings.tsv` against the recording before adopting them.

## Search from the Bible folder

```sh
python3 bible.py argument-status
python3 bible.py arguments --reference "Romans 4:2" --status checked
python3 bible.py arguments --subject "Faith and works" --kind objection
python3 bible.py arguments "assembly" --preacher Mejia --full
python3 bible.py arguments --id 29f5e0d9358826ab --kind objection --speaker "I Think Biblically"
python3 bible.py dossier 0f8a90460872824a
python3 bible.py search "justified by works" --phrase
python3 bible.py verse "Romans 4:2" --diverse
python3 bible.py context 0f8a90460872824a 14:55 18:02
python3 bible.py read "Romans 4:1-8"
python3 bible.py leads "faith works" --relation challenge -n 4
```

- A word search matches all supplied words across the indexed fields, including objections. The subject filter expands terms from the [concordance](../curation/topics.tsv). It aids discovery and can match more than one doctrine.
- A verse search matches explicit verse ranges containing that verse. A chapter search also includes chapter-only references. A book alone matches all indexed references in the book. Verify the KJV in context.
- The preacher filter matches the recording label. The speaker filter matches the credited voice on an entry, defaulting to the recorded preacher when no other voice is given. Read the voice, role and response before attribution. The full-recording filter selects records labeled as recordings lasting at least 20 minutes. It cannot certify that the recording is uncut.
- A lead marks wording that could introduce a reason, consequence, interpretation, challenge, contrast or application. The initial scan covered every eligible caption file, including those with no matches. English markers miss implicit and non-English arguments and can flag irrelevant speech. Search the original captions with `search`, `verse` and `context` throughout the extraction.

## Coverage and storage

The caption library includes clips and guest material. A recording's presence does not establish a pastor's affiliation. The [shared-wording audit](OVERLAP.md) flags texts with substantial overlap. Always check for a common source before treating two records as corroboration. An exact text copy points to the indexed original and counts once. Timestamps on a copy can differ. The [gap audit](GAPS.md) lists possible alternate copies separately. No audio was downloaded or transcribed for this run.

Each argument belongs to the section where it starts. Sections last about 25 minutes with adjacent context. A locator matches 4–10 consecutive caption words after normalizing punctuation and case. For selected sections the reviewer compares the draft with the cues and available KJV excerpts and can add missed arguments, correct errors or flag uncertainty. Broad references and long passages may lack a full excerpt.

`library/arguments/arguments.sqlite3` holds the recording catalog, queue, reader and review payloads, active arguments and full-text index. `evidence.sqlite3` holds raw search leads and cue coverage. The databases are outside Git. Keep a private backup of the whole library, including the captions. Pause and let active work finish before copying the folder. The notes here and the extraction code are in local Git.

## Continue the finite run

Resuming continues the selected work on existing captions. Deferred sections stay deferred when this run finishes. The process shares a local `codex app-server` over standard input and output (stdio). Each reading runs in a separate temporary thread with tools disabled. The runner increases concurrency as service capacity and available memory allow.

Searches and saved results stay on the Mac. Model calls send caption sections, labels and instructions to Codex. Review calls also include drafts and KJV excerpts. They require a network connection and use the existing ChatGPT sign-in and account usage. There is no paid API fallback or scheduled task.

The process saves each completed section. It can wait through usage limits, pause for sign-in or low disk space, or stop when the Mac restarts. Sleep delays progress. Reopen the progress page to see a fresh snapshot, or check `argument-status` for current activity. A stale snapshot by itself does not prove a worker is alive. Run these commands from the Bible folder as needed.

| Task | Command |
|---|---|
| Let active sections finish and pause | `python3 -m tools.claims.run pause` |
| Resume the unfinished queue in the background | `python3 -m tools.claims.run background` |
| Refresh the local report immediately | `python3 bible.py argument-report` |
| Verify saved entries against captions and payloads | `python3 -m tools.claims.quality` |
| Validate the missing-text audit offline | `python3 tools/gaps.py` |

After a change to the catalog, captions or labels, pause first. Rebuild the study index, then run `python3 -m tools.claims.run plan`. Changed recordings lose their old active results. Retired results stay in the database. Refresh the preliminary lead index with `python3 -m tools.claims.mining` if captions have changed. Resume the queue. Inspect the event log and held sections before retrying a specific recording with `python3 -m tools.claims.run retry ID` while paused. A drained queue may still have missing text and unresolved cases.
