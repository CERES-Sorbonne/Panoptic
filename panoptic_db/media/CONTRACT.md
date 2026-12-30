# media.db contract

What `media.db` is and does. If something is not here, it does not exist.
Nothing is added here or in the code without David's approval. Every rule needed is here, in as few words as possible.

What is still open, and where the code does not follow this page yet, is in [TODO.md](TODO.md).

## 1. What it stores

Images, by content. A content is only a number here, given by the caller.

| Object | What it is |
|---|---|
| small images | a fixed set, the same for each content, all of it or none: 16, 64 and 256 px, and the mean colour |
| large image type | a size of image. Fields: name, format (`jpeg`, `png` or `webp`), maximum width, maximum height, and `at_import`, stored for the application. No maximum on both sides means full size. There can be none |
| large image | the encoded image of one content for one large image type |

The small images are:

| Image | Format |
|---|---|
| mean colour | RGB, 3 bytes |
| 16 px | 16 × 16 pixels, RGB, not encoded (768 bytes). The whole image, stretched to the square |
| 64 px | WebP, 64 px at most on each side, real proportions |
| 256 px | JPEG, 256 px at most on each side, real proportions |

## 2. Rules

1. **Nothing here is history.** No commit, no undo. A write replaces what was there.
2. **Nothing is removed unless it is asked.**
3. **The sizes and formats of the small images are fixed.** Changing them is a new version of the file.
4. **The size and format of a type are set once**, at its creation. Only its name and `at_import` can change.
5. **The name of a type is unique.** **Its id is never given twice**, even after it is deleted.
6. **A large image belongs to a type.** Deleting a type hides its images at once, and frees its name. They stay in
   the file until `clean` removes them. Deleting one that is already deleted, or never existed, is accepted.
7. **Removing a content removes all of it:** its small images and its large images, those of deleted types included.
   Removing one that has nothing is accepted.
8. **A write with any invalid data is refused as a whole.** It then writes nothing. Values are checked, never converted.
   Invalid:
   - an id that is not a whole number from 1. A read refuses it too;
   - an incomplete set of small images, a 16 px image that is not 768 bytes, a colour that is not 3 bytes, an empty image, the
     same image twice in one write;
   - a type that does not exist, for a large image or a change;
   - an empty or taken name, an unknown format, a maximum that is not a whole number from 1, an `at_import` that is not true
     or false.

   The images are not decoded: their real size and format are not checked.
9. **The number of large images of each type is stored**, and written in the same transaction as the images. No trigger.
10. **Only this code writes the file**, and it reads no other file.
11. **One connection is used by one thread at a time.** Any number of connections can read while one writes.

## 3. Operations

| Operation | Does |
|---|---|
| `add_type(name, format, max_width, max_height, at_import)` | a new large image type; returns its id |
| `update_type(id, name, at_import)` | changes its name and `at_import` |
| `delete_type(id)` | deletes a type and hides its images (rule 6) |
| `clean()` | maintenance: removes the images of deleted types and gives the free space back to the disk, by rewriting the file. Every other write waits, and fails after 30 seconds. It needs free disk space, up to twice the size of the file. If another connection is in use, the space can come back later, at the latest when the last connection closed is one that can write |
| `put_small(images)` | writes the small images of contents: the 16, 64 and 256 px ones of each, and its mean colour |
| `put_large(images)` | writes large images, each with its type and content |
| `remove_contents(contents)` | removes all that belongs to these contents (rule 7) |

Reads:
- small images: those of a list of contents for one size, which of a list of contents have them, the colours of all contents;
- large images: the types with their number of images, one image, those of a list of contents for one type, which of a list
  of contents have one;
- every content that has an image.

## 4. Not in the core

Making the images and the mean colour, choosing which to make, when, and which to show, and knowing what a content is or if it
still exists. A file of an older format is refused: converting it is a separate step.
