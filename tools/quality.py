"""Remove unusable caption tracks from search while preserving the original files."""

import re

from tools.core import connect


def issue(text):
    words = re.findall(r"[^\W\d_]+", text.lower())
    if not words:
        return "No words in transcript"
    if len(words) < 6:
        return "Fewer than six words"
    distinct = len(set(words))
    if (len(words) > 60 and distinct <= 12) or (len(words) > 1000 and distinct < 45):
        return "Mostly repeated boilerplate"
    return None


def check(c):
    # Once per caption version. Indexed stamps change when a cached file is replaced.
    c.execute("CREATE TABLE IF NOT EXISTS checked(id TEXT PRIMARY KEY,stamp INTEGER)")
    rows = c.execute("""SELECT id,stamp FROM sermons s WHERE local=1 AND duplicate_of IS NULL
           AND NOT EXISTS(SELECT 1 FROM checked k WHERE k.id=s.id AND k.stamp=s.stamp)""").fetchall()
    flagged = []
    with c:
        for i, row in enumerate(rows):
            sid = row[0]
            text = " ".join(
                r[0] for r in c.execute("SELECT body FROM passages WHERE sermon=?", (sid,))
            )
            error = issue(text)
            if error:
                flagged.append((sid, error))
                c.execute("DELETE FROM passages WHERE sermon=?", (sid,))
                c.execute(
                    "UPDATE sermons SET local=0,issue=?,duplicate_of=NULL WHERE id=? OR duplicate_of=?",
                    (error, sid, sid),
                )
            c.execute("INSERT OR REPLACE INTO checked VALUES(?,?)", tuple(row))
    print("Caption quality checked", len(rows), "withheld", len(flagged))
    return flagged


if __name__ == "__main__":
    print(check(connect(write=True)))
