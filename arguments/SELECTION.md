# Focused sermon readings

[Live progress](PROGRESS.md) · [8,371 selected sections](../library/arguments/selection.tsv) · [Coverage by recording](../library/arguments/coverage.tsv) · [How to search](README.md)

The queue selects **8,371 of 31,030** previously unread sections across **4,975 recordings**. That is about 3,211 hours of caption time. All **22,659 deferred sections** remain available for study through the caption search. The run preserves earlier work, including 43 outstanding reviews. It applies no date cutoff and uses existing captions only.

## What the selection covers

1. The local index groups caption text into blocks of roughly 70 seconds. For each detected KJV chapter in a block, it records the preacher label and nearby signs of a reason, consequence, interpretation, challenge, contrast or application. A chapter can also appear without a reasoning marker.
2. The selector credits combinations already represented in indexed or checked sections. It includes 621 sections from priority studies, flagged recordings, discussions, events or uncertain speaker labels.
3. It repeatedly selects the section adding the most remaining combinations, breaking ties by recording ID and start time. The resulting list represents all **55,314** additional combinations detected in the waiting queue. The worker interleaves high-coverage sections with priority readings and reviews.

This measures coverage of search clues. A connection between a verse and a nearby statement still needs verification. A passage may support several arguments, an incidental teaching may lack a reference, and a recording label can differ from the actual speaker. A missing entry in the argument index cannot establish what a preacher believes.

## Use the full library

Ask questions normally in the Bible project. When an answer depends on a passage, check the KJV and surrounding captions, including deferred material. For example, these searches reach recordings deferred in full.

```sh
python3 bible.py search "in the same breath" --id 05f27326ebd3ac0e --phrase
python3 bible.py verse "Matthew 19" --id 0668b489fdfbeb00
python3 bible.py context 05f27326ebd3ac0e 07:14
```

The selection is saved in the argument database. Restarting the queue preserves the same selection. The [section list](../library/arguments/selection.tsv) records the order of selection and how many new combinations each choice contributed. Use the [progress report](PROGRESS.md) for completed readings, holds and caption gaps.
