# data.db contract

What `data.db` is and does. If something is not here, it does not exist.
Nothing is added here or in the code without David's approval. Every rule needed is here, in as few words as possible.

What is still open, and where the code does not follow this page yet, is in [TODO.md](TODO.md).

## 1. What it stores

The data that describes a collection of contents: images first, other types of files perhaps later. It must be true on every computer.
Never in it: what a scan finds on a disk or its result (`sync_status`), thumbnails, vectors,
interface state. A source's `root_url` is its path or address.

| Object | What it is |
|---|---|
| content | what a file holds, whatever its name and its place. Everything points to its id; its hash is unique and tells at import whether the content is already there. Fields: kind (1: image, the only one for now), hash |
| subcontent | a content that is a part of another one, its parent. The parent is never a subcontent itself. A subcontent is always an image. It has a zone: a box and an optional outline inside it. Its hash is made of its parent's hash and of its box and outline. It can have an `info`, a free JSON object that says where it comes from, such as a label and a confidence. It is written at its creation and never changes |
| instance | one entry of the collection: an ordered list of contents, subcontents included. |
| source, folder, file | where contents come from. They only organise. A source has a type (`local` or `iiif`), a name and a `root_url`, which is never empty. A file is a name in a folder and points to one content. It has a date, or none when it is unknown |
| property | a column: name, type, level, group and writer |
| property group | a named group of properties |
| tag list, tag | the tags of a property. A tag has a name, a color and optionally parent tags. The parents of a tag are in the same list |
| value | one cell: a property and a row |
| commit | one change: its author, source, date, group, and whether it is active |

A property is on one level: `instance` or `content` (subcontents included). A read can leave out the
subcontents.

Types: `number`, `checkbox`, `date`, `color`, `text`, `url`, `path`, `image_link`, `tag`,
`multi_tags`, `weighted_multi_tags` (each tag of a cell has a weight from 0 to 1),
`zones`.

**Zones.** A `zones` cell is the list of the zones found in a content. Its property is of level `content` and has
a tag list. A zone is `[x0, y0, x1, y1, polygon, labels]`: a box in 1/10000 of the full image, an
optional outline inside it, and labels, each a tag with a weight from 0 to 1.
- A write always sets the whole list, and its order is kept; an empty list clears the cell. A zone is known by its
  position, which means nothing outside its cell.
- A zone is a note on a content, not a content. To use it as an image, create a subcontent with the same zone:
  it is a copy, and neither depends on the other.

**Built-in properties:** `width`, `height`, `format`, `size` (bytes), on contents, written at import. Ids 1 to 100
are reserved for them, and no commit can create, change or delete one. They describe a whole file.

Ids, the hash of a content, and the name, folder, path and date of a file are not properties: they are fields, read
with their object. A content can have several files, or none. The path is the original path or URL, made of the
source, the folders and the name. When the name of a file is itself a URL, it is the whole path. It can be read without the original files.

## 2. Rules

1. **Every data write is a commit.** Nothing is written without being logged. One exception: the
   zone and the `info` of a subcontent. They are immutable: written once with its creation, they go only when
   the subcontent is erased. So their table is both the history and the result.
2. **The state is the active commits, applied in order.** Applying them again from zero gives
   the same tables.
3. **A commit with any invalid data is refused as a whole.** It then writes nothing. Using an object that is
   deleted or unknown is invalid. Clearing a cell or removing a tag counts as using it.
   Only `Delete` and `Restore` accept a deleted object. Two deletes count as two: both must be undone.
   **A commit holds only deletes, only restores, or only writes** (all the other changes). An action that needs
   several kinds uses several commits of one group: restores first, deletes last, so that nothing is lost if it
   stops halfway.
   **A commit changes each object and each cell at most once.** The order of its changes does not count: an object
   it creates can be used in it.
4. **A commit can be switched off or on**, whatever was built on it, until it is compacted. A switch is
   never refused for a conflict. Commits of one group switch together.
5. **Deleted means hidden, not erased.** Deleting keeps track of what must stay out of the project;
   erasing forgets it. A deleted object is still there, and it blocks what an active one
   blocks: its id, its hash and its name in its folder stay taken. An object whose creation
   is switched off is deleted in the same way: only what brings it back differs, switching off the
   commit that deleted it, or switching on the one that created it.
   Once its deletion is compacted, only a `Restore` brings an object back. Once erased, nothing does.
   Only once it is erased can a create name its id again: it is then a new object, with nothing of the
   old one. Ids given automatically are always new.
6. **What belongs to a deleted object is hidden with it**, and comes back with it: the folders of a
   source, the subfolders and files of a folder, the files, values and subcontents of a content, the values of an instance,
   the tags of a list and the properties that use it, the values of a property and the cells of a tag.
   What only names a deleted object stays, and no longer shows it: a property and its group, an instance and its
   contents, a tag and its parents, a zone and its labels.
   **Contents and instances never go by themselves.** A content stays, with its values, when its last
   file is deleted: a content can be known without its file. An instance stays, with its values, when
   its contents are deleted. The same holds for an erase.
7. **Values are checked, never converted.** `"12"` is refused for a number. A checkbox is true or false. A color is
   a 64-bit integer. A number is a 64-bit integer or a finite decimal. Only a date is converted: `YYYY-MM-DD`, with
   an optional time (`T10:30:00`, or a space instead of `T`, then optionally `.123` and `Z`), is stored in
   milliseconds. It is always read as UTC; another time zone is refused.
   A list never holds the same tag, parent, content or zone (box and outline) twice.
8. **Every change to the data gets the next sequence number**, so a reader can ask what changed since N. After
   a compaction or an erase that did something, everything must be loaded again.
9. **Folders and files are created or deleted, never changed.** A renamed or moved one is a new one. A source
   can change its name and its `root_url`, not its type.
   A content never changes. A property never changes type or level. A file points to a root content. A folder and
   its parent are in the same source.
10. **Unique:** a content's hash (so one zone exists once in its parent), a file's name in its folder, a folder's name in its parent, the
    root folder of a source. The name of a local file or folder is never empty,
    `.` or `..`, and has no `/` or null character. The rule is the same on every computer.
    The name of the root folder is not checked.
11. **Tags have no loop:** a tag is never inside itself, by its parents.
    - A write that adds a link closing a loop is refused, so that its author is told.
    - Any other loop (a switch, a restore) is accepted, and broken when the tags are read: links are taken by tag id,
      smallest first, then by parent id, and the one that would close the loop is hidden. It comes back when the
      loop is gone.
12. **Tag lists stand on their own.** A list and its tags can exist before any property, and stay when a
    property that used them is deleted. Several properties can share a list.
    - A property of type `tag`, `multi_tags`, `weighted_multi_tags` or `zones` has exactly one list, given at its
      creation, for good. Other types have none.
    - A tag belongs to exactly one list, for good.
13. **A property can have one writer.** Its values are then only written by commits of that source. By default
    everybody can write them. It says nothing about the property itself, nor about switching a commit. The
    writer of the built-in properties is `system`. A writer is never an empty text.

Example, tags A and B merged into A (two commits of one group: A put on B's cells, then B deleted):
- creation of A switched off: the cells are empty, B stays deleted;
- creation of B switched off: nothing visible changes;
- a B cell switched on again after the merge: the cell is empty, B is deleted.

## 3. Operations

| Operation | Does |
|---|---|
| `commit(source, author, changes, group)` | writes one commit. With nothing to write, it creates no commit. `group` is the id of an active commit that is not compacted |
| `set_commit_active(commit, on)` | switches a commit, with its group. Does nothing if the commit is unknown or compacted |
| `reserve_ids(table, n)` | gives ids for objects about to be created |
| `register_contents(hashes)` | the same for contents: the existing id when the hash is known. It creates nothing |
| `compact(commit)` | a rare maintenance action: merges the history up to a commit, which can then no longer be switched. It only shortens the history: no object is changed or removed. Never splits a group. An object whose creation is switched off becomes a deleted object, which a new `Restore` can bring back. Its older `Restore`s are removed from the history, and so is a commit left with nothing |
| `erase(objects)` | permanently removes deleted objects and what belongs to them, whatever hid them (rule 5). Without objects, erases everything that is deleted. What is not deleted stays. It also removes the cleared cells. A commit left with nothing is removed from the history, and can no longer be switched. Cannot be undone |

The changes of a commit:

| Change | Does |
|---|---|
| `Create(table, id, fields)` | a new object. Its id is one given by `reserve_ids`, or any free id chosen by the caller, so that instances can keep the ids of the user |
| `Update(table, id, fields)` | sets some fields. One that never changes (rules 9 and 12) cannot be in it. A list is replaced as a whole, hidden members included |
| `Delete(table, id)` | deletes an object |
| `Restore(table, id)` | brings back a deleted object, with what belongs to it. It wins over all older deletes. Refused if the creation of the object is switched off, or if what it belongs to stays deleted |
| `Value(property, row, value)` | sets or clears a cell. It wins over all that older commits did to the cell, whatever is switched or comes back later. |
| `AddTags(property, row, tags)` | adds tags to a multi-tag cell, and leaves the others, hidden ones included. For weighted tags, each comes with its weight, as in `Value`, and replaces the one the tag had |
| `RemoveTags(property, row, tags)` | removes tags from a multi-tag cell, and leaves the others, hidden ones included |

Reads: objects by id, one column of values, the number of cells of each tag of a `tag`, `multi_tags` or
`weighted_multi_tags` property, the zones that have a tag, the deleted objects of a table that a `Restore` can bring back, the history, and what changed since a sequence.

## 4. Not in the core

Merging tags, importing, scanning (a file edited in place is not detected), CSV, plugin helpers, the format sent to the front. They read,
then build a commit.

Undo and redo: the application keeps each user's list in memory while it runs, chooses a commit, then
calls `set_commit_active`. `data.db` stores nothing for it.
