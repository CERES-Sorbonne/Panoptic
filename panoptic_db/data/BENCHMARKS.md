# data.db measurements

2026-12-30, Apple M2, 16 GB, Python 3.13, SQLite 3.47. Made with `python tests/bench.py`, on a made-up project of 150,000
contents, each with one file and one instance. Other programs were running. The import, the large writes and the
deletes of many objects take a time proportional to their size.

## Large writes, one commit each

| Write | Time |
|---|---:|
| import: 150,000 contents, files and instances | 14.9 s |
| a number on each instance | 2.2 s |
| a text on each content | 2.1 s |
| 2 tags on each instance | 4.9 s |
| 2 zones on 1 content in 10 | 0.5 s |

The file is then 124 MB, with 1.07 million rows in the history.

## Small writes

| Write | Time |
|---|---:|
| 1 number | 0.3 ms |
| 1,000 numbers | 33 ms |
| 1,000 cells of tags, set | 69 ms |
| 1,000 tags added | 36 ms |

## Reads

| Read | Time |
|---|---:|
| a column of numbers, or of texts | 95 ms |
| a column of tags | 150 ms |
| a column of zones (15,000 cells) | 34 ms |
| the number of cells of each tag | 34 ms |
| every instance | 216 ms |
| every file | 166 ms |
| changes: nothing new | 0.1 ms |
| changes: 1,000 numbers | 1.4 ms |

## Delete, undo, restore

| What | Delete | Undo | Restore |
|---|---:|---:|---:|
| 1 tag, used by about 3,000 cells | 2 ms | 1 ms | 0.4 ms |
| a property with 150,000 cells of tags | 0.2 ms | 0.2 ms | 0.2 ms |
| 50,000 instances | 1.9 s | 2.4 s | 3.9 s |
| a source with 150,000 files | 2.6 s | 3.3 s | 3.1 s |

The cells of a deleted tag or property stay in place, hidden: this is why it is immediate.

## Maintenance

| Action | Time |
|---|---:|
| compact the whole history, 1.2 million rows | 2.8 s |
| erase 1 tag | 0.2 s |
| erase a source with 150,000 files | 2.4 s |

This compaction removes 11% of the rows of the history: an import already has one row per object. The file keeps its size.

## Choices rejected on a number

Measured on an older format of the history, with up to 9 million rows. Only the comparisons still count.

| Choice | Measured |
|---|---|
| one value table per type | size, loads, writes, undo and queries within ±5% |
| typed columns in one table | 2% larger, no gain |
| history sorted by commit first | listing a commit 3× faster, undo 2× slower, same size |
| one column for `value` and `changes` in the history | 2% smaller, no faster |
| history without an index on the commits | 36% smaller, but finding the rows of a commit takes 150 ms instead of 3 µs |
