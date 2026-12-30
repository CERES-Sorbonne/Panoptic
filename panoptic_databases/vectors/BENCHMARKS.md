# vectors.db measures

M2, 2026-12-30, synthetic vectors of 512 floats. *Uncached*: the file was removed from the disk cache first.

## Page size: 64 KB

500,000 vectors, one type, written 2,000 at a time. Median of 9 for 2,000 vectors, of 3 for the others.

| | 64 KB | 32 KB | 16 KB | 8 KB |
|---|---|---|---|---|
| write, checks included | 5.6 s | 6.0 s | 6.5 s | 8.2 s |
| file | 1.07 GB | 1.10 GB | 1.18 GB | 1.37 GB |
| whole type, uncached | 1.2 s | 1.35 s | 1.9 s | 2.0 s |
| whole type, cached | 0.58 s | 0.58 s | 0.60 s | 0.69 s |
| 2,000 at random, 8 parallel reads, uncached | 94 ms | 63 ms | 42 ms | 45 ms |
| 2,000 at random, 1 read, uncached | 291 ms | 398 ms | 368 ms | 415 ms |
| 2,000 at random, 1 read, cached | 17 ms | 13 ms | 11 ms | 11 ms |
| 50,000 at random, 8 parallel reads, uncached | 0.85 s | 0.88 s | 0.93 s | 0.67 s |

Large pages are better to write and to read whole types, small ones for a few scattered vectors.

## 1M vectors, 64 KB pages

- Write: 11.7 s, of which 4.7 s for the checks; the longest group of 2,000 took 154 ms. File: 2.13 GB.
- Whole type: 2.5 s uncached, 1.25 s cached. Reading the file without SQLite: 1.5 s uncached.
- The ids of the type: 0.46 s uncached. Every content id of the file: 0.75 s uncached.

## Deleting a type

Two types of 200,000 vectors, 902 MB. `delete_type`: 0.2 ms. `clean`: 2.0 s, and the file is then 426 MB.

## Why vectors have their own file

Before `vectors.db`, with 1.44M vectors of 512 floats in a `media.db` of 102 GB: reading them all took 34 s uncached and
10.7 s cached. In a file of their own with 64 KB pages: 0.9 to 1.0 s, partly cached.

## Maps and trees

5M images, checks included, median of 4, in the disk cache. The parts are of 4 MB.

| | Write | Read all the arrays |
|---|---|---|
| map, 60 MB | 0.22 s | 0.02 s |
| tree, 80 MB | 0.21 s | 0.02 s |

The list of 8 maps takes 0.3 ms, deleting a tree 0.02 s. One row per point, as before: 7.6 s to write, 3.6 s to read.
