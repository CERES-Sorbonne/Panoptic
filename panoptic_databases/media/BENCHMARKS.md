# media.db measurements

## Measured for the map

2026-12-29, M2. The goal is several millions of images, on a 4K screen. The 16 px images and colours are synthetic (5M, 4.1 GB), the images are those of wikiart.

- All 5M colours: in blocks of 4,096, 93 ms not cached, 5 ms cached; one row each, 2.2 s.
- 16 px images by content id, 8 parallel reads, not cached: 8,100 in 142 ms, 32,400 (a 4K screen at 16 px) in 504 ms. With
  one read, 22,500 take 4.4 s instead of 477 ms.
- 8,100 images (a 4K screen at 32 px), not cached: 81 ms from a 64 px WebP type (878 bytes each, in its own table), 313 ms from
  the 256 px JPEG one.
- Format of the 256 px images, on 2,000 of wikiart: JPEG 75, 10.7 KB, encoded in 0.18 ms, decoded in 0.25 ms; WebP 75, 8.5 KB, 2.1 ms
  and 0.68 ms.

## Measured on this code

2026-12-30, M2, with its checks, images of the sizes of wikiart (small set: 12 KB).

- `put_small`, by 500: 150,000 contents in order in 9.9 s; 20,000 with ids at random among 5M in 5.7 s.
- `remove_contents`: 20,000 contents in 1 s.
- `delete_type`: 5 ms.
- 5M contents, cached: `colors()` 5 ms (20 MB: 4 bytes each), `content_ids()` 0.3 s (about 2 s with 6M large images), `having_small()` of 32,400 in 11 ms.

## Giving the space back after a type is deleted

2026-12-30, M2. 16,000 contents written as by an import, small and large (140 KB) images mixed: 2.4 GB. The large type is deleted.

| | `auto_vacuum = INCREMENTAL`, by steps | `VACUUM` (chosen) |
|---|---|---|
| remove the images, then give the space back | 0.7 + 21.2 s | 9.1 + 2.2 s |
| file size after | 203 MB | 203 MB |
| 2,000 images of 16 px, not cached, one read: before, after | 201, 219 ms | 209, 46 ms |
| the same at 256 px | 532, 526 ms | 534, 366 ms |

The faster reads after `VACUUM` are those of a small file with only small images in it. With the large images still there, it brought
no clear gain: it is not worth running after an import.

## Do large images slow down the small ones? No

2026-12-30, M2. Two files with the same small images, one of them with large images too, written in the same batches as by an import.
Not cached, random ids, 8 parallel reads, the two files read in turn. Median of 9, in ms: small images alone, then with large ones.

| | 100,000 contents: 1.3 GB, 15.3 GB (large: 140 KB) | 500,000 contents: 6.3 GB, 14.5 GB (large: 16 KB) |
|---|---|---|
| 8,000 images of 16 px | 138, 128 | 142, 136 |
| 32,000 images of 16 px | 486, 456 | 378, 370 |
| 8,000 images of 64 px | 140, 139 | 141, 137 |
| 8,000 images of 256 px | 342, 347 | 269, 260 |
| 8,000 random pages of the file, without SQLite | 211, 245 | 157, 152 |

Another session used the machine during the first column. What costs is reading scattered ids from the disk, about as much as reading as many
random pages. With one read, 2,000 random images of 16 px take 280 ms, and 2,000 with ids that follow each other 11 to 16 ms.
