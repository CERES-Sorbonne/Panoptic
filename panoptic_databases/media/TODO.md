# media.db TODO

The only place for what is open in `media.db`. A point leaves this list when it is solved; a decision then goes into
[CONTRACT.md](CONTRACT.md). Sharing with another project is put aside, in [LATER.md](../LATER.md).

Scope: `panoptic_databases/media/` only. The core here is new and independent: it imports only `panoptic_databases/sqlite.py`. The
application still runs the old code, in `panoptic_back/panoptic/core/databases/media/`.

## Outside the core, when the backend uses it

- A content deleted in `data.db` can come back: keep its images. When it is erased, call `remove_contents`.
- Without the original files, `media.db` holds the only images left: warn before a type is deleted.
- `clean` is a maintenance action: offer it after a type is deleted, check the free disk space before, and stop the tasks that write.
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
