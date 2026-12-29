# media.db TODO

The only place for what is open in `media.db`. A point leaves this list when it is solved; a decision then goes into
[CONTRACT.md](CONTRACT.md). Sharing with another project is put aside, in [LATER.md](../LATER.md).

Scope: `panoptic_db/media/` only. The core here is new and independent: it imports only `panoptic_db/sqlite.py`. The
application still runs the old code, in `panoptic_back/panoptic/core/databases/media/`.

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
- `delete_type`: 5 ms. `clean(200)` on images of 140 KB, not cached: 68 ms, 101 ms at most. 20,000 images in 6.9 s.
- 5M contents, cached: `colors()` 5 ms (20 MB: 4 bytes each), `content_ids()` 0.3 s, `having_small()` of 32,400 in 11 ms.

## Outside the core, when the backend uses it

- A content deleted in `data.db` can come back: keep its images. When it is erased, call `remove_contents`.
- Without the original files, `media.db` holds the only images left: warn before a type is deleted.
- After a type is deleted, and when a project opens, call `clean` in a background task until nothing is left.
- A subcontent has its own small and large images, like any other content.
- The map uses the atlas. It must show the colours, then the 16, 64 and 256 px images, by size on screen, and only what is
  in view.
  To decide with the front: one image per place on screen, so that none is behind another. The number shown then depends only
  on the screen.
- The project or the interface asks the user beforehand how many images to expect, and sets `at_import` from it. At the
  averages of wikiart, 5M images take 63 GB in small images, which are always made, and 700 GB at 1024 px.
- The images are sent as `image/jpeg`, whatever the format of their type.
- After an erase, a task already running can still write images of the erased contents. As `data.db` accepts the id of
  an erased content for a new one, that new content would show the old image. Remove the images before the id can be used again.
- PanopticML reads the images through the private `_media_db()`, and still by `sha1`, a column that no longer exists. The
  plugin interface now has `get_image_bytes`, by content id.
- Convert the old files (versions 1 to 4): the images and the types, without the vectors of the versions 1 to 3, which go to
  `vectors.db`. The atlas is dropped; the small images are made from the old ones or the originals. The upgrade steps are in the `create.py` of the old code.
- A task that writes images must accept a refusal: the type may have been deleted meanwhile.
