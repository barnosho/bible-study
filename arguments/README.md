# Sermon arguments

[Current progress](PROGRESS.md) · [Coverage by recording](../library/arguments/coverage.tsv) · [Caption gaps](GAPS.md) · [Intervals without words](../library/arguments/intervals.tsv) · [Back to Bible](../README.md)

Ask a Bible question in this project. For example, “Why does James call Abraham justified by works? Trace the reasoning from the sermon, then test it against Romans 4.” The study instructions direct Codex to read the KJV, follow the preacher's argument and check the original captions. Your [convictions](../personal/convictions.md) stay separate.

## Read four examples

| Recording | What to look for |
|---|---|
| [Steven Anderson · James 2 In Context](readings/james-2.md) | The reported objection about faith without works and the response at 17:06–17:34. The last cue cuts off mid-sentence. |
| [Bruce Mejia · Universal Church Vs The Body Of Christ](readings/body-of-christ.md) | How he connects Ephesians 4 to the assembly and how he answers alternative interpretations. |
| [Dillon Awes · Biblical Baptism](readings/biblical-baptism.md) | Why he appeals to the account of the Ethiopian in Acts 8 at 04:27 and how he handles objections about baptism in Jesus’ name. |
| [Jonathan Shelley · Why Water Baptism](readings/why-water-baptism.md) | How he distinguishes the mode of baptism at 06:25 from the prior condition of faith at 07:13. |

These are snapshots of readings with two passes done. The [progress page](PROGRESS.md) links to the latest notes for selected recordings. Search the database for all others. A checked passage can be useful while the rest of the sermon is still in progress.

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

**Checked** means the section passed another model reading, time and text checks and KJV reference validation. This is a check of attribution and evidence. It does not settle whether an interpretation follows from Scripture or guarantee that every argument was recovered. **Draft** means the second reading is pending. **Needs review** marks unresolved uncertainty or validation problems. [Held sections](../library/arguments/held.tsv) include the reason for a hold. Raw submissions remain available in the private database when some proposed entries fail validation.

An archive label identifies the recording. A voice can be a guest, a critic in an embedded clip or a person the preacher quotes. For instance, [Anderson introduces a response at 00:03](https://www.kjv1611only.com/video/02preaching/Sermons_Pastor_Anderson/DEBUNKED_Errors_King_James_Bible.mp4#t=3). The original title belongs to the video he answers. [Corrections](../curation/DECISIONS.md) preserve the source labels. New [label findings](../library/arguments/label-findings.tsv) are held for comparison with the recording before adoption.

## Search from the Bible folder

```sh
python3 bible.py argument-status
python3 bible.py arguments --reference "Romans 4:2" --status checked
python3 bible.py arguments --subject "Faith and works" --kind objection
python3 bible.py arguments "assembly" --preacher Mejia --full
python3 bible.py arguments --id 29f5e0d9358826ab --kind objection --speaker "I Think Biblically"
python3 bible.py dossier 0f8a90460872824a
python3 bible.py context 0f8a90460872824a 14:55 18:02
python3 bible.py read "Romans 4:1-8"
python3 bible.py leads "faith works" --relation challenge -n 4
```

- A word search matches all supplied words across the indexed fields, including objections. The subject filter expands terms from the [concordance](../curation/topics.tsv). It aids discovery and can match more than one doctrine.
- A verse search matches explicit verse ranges containing that verse. A chapter search also includes chapter-only references. A book alone matches all indexed references in the book. Verify the KJV in context.
- The preacher filter matches the recording label. The speaker filter matches the credited voice on an entry, defaulting to the recorded preacher when no other voice is given. Read the voice, role and response before attribution. The full-recording filter selects records labeled as recordings lasting at least 20 minutes. It cannot certify that the recording is uncut.
- A lead marks wording that could introduce a reason, consequence, interpretation, challenge, contrast or application. The initial scan covered every eligible caption file, including those with no matches. English markers miss implicit and non-English arguments and can flag irrelevant speech. Search the original captions with `search`, `verse` and `context` throughout the extraction.

## Coverage and storage

All distinct usable caption texts in this snapshot enter the reading queue, including clips and guest material. A recording's presence does not establish a pastor's affiliation. The [shared-wording audit](OVERLAP.md) flags texts with substantial overlap. Always check for a common source before treating two records as corroboration. An exact text copy points to the indexed original and counts once. Timestamps on a copy can differ. The [gap audit](GAPS.md) lists possible alternate copies separately. No audio was downloaded or transcribed for this run.

Each section owns the arguments starting in its time range. Sections last about 25 minutes and have up to 100 seconds of adjacent context on either side. The reviewer compares the draft with the cues and available KJV excerpts and can add missed arguments, remove errors or request review. The current reviewer also sees possible missed reasoning cues and available neighboring entries. Word locators match 4–10 consecutive words after normalizing punctuation and case. A reference must resolve within the local KJV. Broad references and very long passages may lack a full excerpt. Always read the cited text before drawing a conclusion.

`library/arguments/arguments.sqlite3` holds the recording catalog, queue, reader and review payloads, active arguments and full-text index. `evidence.sqlite3` holds raw search leads and cue coverage. The databases are outside Git. Keep a private backup of the whole library, including the captions. Pause and let active work finish before copying the folder. The notes here and the extraction code are in local Git.

## Continue the finite run

The four workers use the existing ChatGPT sign-in in Codex. The Mac stores the results. Each model call sends a public caption section, recording labels and task instructions to Codex. The reviewer also receives draft notes and KJV excerpts. Searches are local. Model calls consume account usage and require a network connection. No account switching, separate API key, audio processing or recurring startup task is configured.

The process saves each completed section. It can wait through usage limits, pause for sign-in or low disk space, or stop when the Mac restarts. Sleep delays progress. Reopen the progress page to see a fresh snapshot, or check `argument-status` for current activity. A stale snapshot by itself does not prove a worker is alive. Run these commands from the Bible folder as needed.

| Task | Command |
|---|---|
| Let active sections finish and pause | `python3 -m tools.claims.run pause` |
| Resume the unfinished queue in the background | `python3 -m tools.claims.run background --workers 4` |
| Refresh the local report immediately | `python3 bible.py argument-report` |
| Verify saved entries against captions and payloads | `python3 -m tools.claims.quality` |
| Validate the missing-text audit offline | `python3 tools/gaps.py` |

After a change to the catalog, captions or labels, pause first. Rebuild the study index, then run `python3 -m tools.claims.run plan`. Changed recordings lose their old active results. Retired results stay in the database. Refresh the preliminary lead index with `python3 -m tools.claims.mining` if captions have changed. Resume the queue. Inspect the event log and held sections before retrying a specific recording with `python3 -m tools.claims.run retry ID` while paused. A drained queue may still have missing text and unresolved cases.
