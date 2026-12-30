# Bible

Ask a question in a Codex chat opened in this folder. The project uses the King James Bible, New IFB sermons from All The Preaching, and the convictions you have stated. You can speak normally. The study instructions are in [AGENTS.md](AGENTS.md).

> How do James 2 and Romans 4 fit together? Show me the argument from Abraham’s life. Then press the strongest objection to it.

> What does “one baptism” mean in Ephesians 4:5? Where do the pastors differ, and have I taken a position?

> I agree with the conclusion, but I’m still studying the explanation of verse 18. Remember that distinction.

## Start here

| To explore | Open |
|---|---|
| Doctrinal arguments by recording, speaker, verse and role | [Argument index](arguments/README.md) · [Selected sections](arguments/SELECTION.md) · [Caption gaps](arguments/GAPS.md) |
| A question with Scripture, arguments and sermon timestamps | [Study index](doctrine/README.md) |
| The wider range of subjects in the archive | [Doctrinal concordance](TOPICS.md) |
| What you have explicitly affirmed | [Convictions](personal/convictions.md) · [Open questions](personal/questions.md) · [History](personal/history.md) |
| Which recordings are searchable and what is missing | [Coverage](COVERAGE.md) · [Uncertain recordings](curation/REVIEW.md) |
| How conflicting titles and speakers are handled | [How labels work](curation/README.md) · [Reviewed recordings](curation/DECISIONS.md) |
| The KJV edition and how its text was checked | [Scripture source](scripture/README.md) |

A useful first study is [James and Paul on justification](doctrine/james-2-and-romans-4.md). The same preacher states an objection at 14:55 and gives his answer at 17:16. You can ask for the passage, the pastor’s interpretation, your own position or a fresh argument within the framework. Each has a different source.

## Working in the project

Open **Bible** as a local folder in Codex. The project instructions travel with the folder. A chat opened somewhere else may have different instructions. You can ask Codex to check or refresh the collection whenever you want. There is no separate subscription, website or database server to manage here.

Git tracks the KJV snapshot, research notes, convictions, corrections and tools. The downloaded catalog, compressed captions, SQLite indexes and title vectors live under `library/` outside Git. Keep that folder in a private backup for an exact copy of the archive. A future download may differ.

With the argument database installed, run `python3 bible.py argument-status` for current counts or `python3 bible.py argument-report` to generate `arguments/PROGRESS.md` and its linked tables locally.

## Research tools

Run from the Bible folder with Python 3.9 or later and SQLite FTS5. The `read` and `find` commands work immediately from the bundled KJV. Without a local index they build a temporary one in memory. Sermon searches require the caption library. Commands are optional for the reader.

```sh
python3 bible.py read "James 2:14-26"
python3 bible.py find "not before God" --phrase
python3 bible.py topics "eternal security"
python3 bible.py arguments --reference "Romans 4:2" --status checked
python3 bible.py argument-status
python3 bible.py search "justified by works" --phrase --full --diverse
python3 bible.py verse "Romans 4:2" --title "James 2"
python3 bible.py related "Can a believer lose eternal life?"
python3 bible.py context 0f8a90460872824a 14:55 18:02
python3 bible.py outline 0f8a90460872824a
python3 bible.py label 5814a8da1455a104
python3 bible.py review "speaker unconfirmed" -n 5
python3 bible.py status --by-source
```

**Search.** Each result points to a group of timed captions. Use `context` to see the original cues. The full-recording filter prefers recordings at least 20 minutes long outside clip folders. Shorter sermons are still searchable without it. `--diverse` returns one match per speaker label. Use `--all` for repeated hits in one sermon.

**Scripture links.** Reviewed passage links appear first. The index also looks for spoken references and sequences of eight consecutive words unique to one verse in the KJV. These are leads. A quotation can be incomplete or misheard, and a shared phrase does not establish a preacher’s conclusion. The local KJV supplies the words to quote.

**Related titles.** The `related` command matches title words and topic aliases. On macOS, `python3 bible.py vectors` adds ranking from Apple’s English sentence model. Search the captions to substantiate an argument.

## Maintenance

The collection draws from the [published archive](https://allthepreaching.com/download-all) and the [site catalog](https://allthepreaching.com/). It covers preaching and salvation materials. Audio and video stay at their source. A church, channel, conference, guest or clip can appear alongside a pastor. See [coverage](COVERAGE.md) before treating a missing search result as a gap in anyone’s teaching.

| Task | Command |
|---|---|
| Check the KJV against the bundled source | `python3 scripture/kjv.py` |
| Verify the project and exercise real searches | `python3 -m unittest discover -s tests -v` |
| Import newly listed captions and refresh the index | `python3 bible.py update` |
| Resume an interrupted download with the saved catalog | `python3 bible.py update --resume` |
| Verify cached captions and download repairs | `python3 tools/sync.py --resume --verify` followed by `python3 bible.py index` |
| Index during an active sync and include its final downloads | `python3 bible.py index --follow` |
| Recheck local files, corrections and the concordance offline | `python3 bible.py index` |
| Build optional title vectors using Swift and macOS Natural Language | `python3 bible.py vectors` |

If a download or repair fails, check `library/progress.json` and run `python3 bible.py update --resume`. The next run rechecks the affected files. If indexing stops because a caption cannot be read, restore file access and run `python3 bible.py index` again. The failed batch keeps its previous search results.

For a damaged search database, stop any active import first. Move `library/study.sqlite3` and any matching WAL and SHM files into a backup folder, then run `python3 bible.py index`. A clone that lacks the caption cache needs `python3 bible.py update` first. The historical catalog can be rechecked with `python3 tools/sync.py --full` followed by `python3 bible.py index`. Keep the original material private. The archive does not refresh automatically. The separate [argument extraction](arguments/README.md) reads the saved snapshot. Pause that queue before changing the source index and resume it after replanning.
