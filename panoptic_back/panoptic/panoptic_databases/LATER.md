# Later

Ideas put aside, to finish the cores of normal projects first. Nothing here is decided or approved, and no core should be
changed to prepare for it.

## Sharing media with another project

Put aside on 2026-12-29.

**Goal:** give someone the miniatures and images already made (and later the vectors), for another project with the same images,
**without giving `data.db`** (copyright, privacy).

**The problem:** content ids only mean something in one project. The contents must be matched by hash, and only `data.db` has
the hashes.

### Preferred idea: a shared folder

An export from the project makes a folder:

| File | Holds |
|---|---|
| `hashes.db` | content id and hash, nothing else. The only new format |
| `media.db` | an ordinary one, with only the miniatures and the image types chosen |
| `vectors.db` | an ordinary one, using the same `hashes.db` |

The other project matches the hashes with its own, then writes the rows under its own ids, with the normal operations. From the
contracts, `media.db` needs nothing new for it. Not built, not tested.

- The files must stay together: without `hashes.db`, the ids mean nothing.
- The folder is imported, never put in place of the project's own files: the ids would show the wrong images.
- To save time, the new project needs it before it makes its images.
- A plain copy of the project's `media.db` is not a good export: it holds every image type, and the images of deleted contents.

### Limits of any sharing by hash

- Only identical files match, not re-saved ones.
- `media.db` holds the images themselves, up to 1024 px: the user must choose what is exported. By default, miniatures only.
- The receiver sees every image of the folder, even those they do not have, and can check if an image they have is in it. If that
  matters: they first send their hashes, and only the matches are exported.

### Other ideas

| Idea | Why not |
|---|---|
| Hashes inside an exported `media.db` | works, and it is one file, but `vectors.db` needs the same code again |
| `media.db` with its own ids and a hash table | a plain copy can be shared, but every read has one more step |
| `media.db` keyed by hash | miniatures are read 2 to 4 times slower, and there are no blocks of colours |
| Hashes only in a separate file, not in `data.db` | `data.db` needs them to refuse duplicates and to create subcontents. A crash between the two files can import an image twice |
| Permanent copy of the hashes next to `data.db` | to keep up to date all the time, for a use only at export |
| One hash file, and one `media.db`, for several projects | an erase in one project removes the images of the others, everyone sees everything, and it is not safe on a network drive |
| Copy from one project folder to the other | needs both `data.db` |

### Measured

5M synthetic contents, M2, by raw SQL, without the checks of the core.

- Hashes: 153 MB, 304 MB with an index on the hash.
- Matching two sets of 5M: about 7 s.
- Export of the miniatures and hashes: 24 s, 4.25 GB.
- Import of 1M miniatures: 17 to 21 s, so about 2 minutes for 5M (estimated).

### To decide then

- An image the receiver already has: kept or replaced?
- Are subcontents exported? They match only if the other project has the same zone.
- How the image types of the two projects are matched, and what to do when only the names are the same.
- The old code (`export_keys.py`, and its use in `project_media.py`): it adds tables to `media.db` and `vectors.db` that the new
  contracts do not have.

## Working on a local copy, then merging it into the server

Explored on 2026-12-30, under discussion. Prototypes only, outside the project.

**Goal:** a project lives on a server. Someone takes a copy, works without the network or its latency, and later merges
their changes into the server, where others have worked meanwhile. Two uses: several people annotating, each at
their own time, and experimenting: plugins, cutting zones, clustering.

### Preferred idea: send the net change

As git does: three states are compared, value by value. The **base** (the server when the copy was taken, a file kept
untouched), the **copy**, and the **server** now.

| Since the base | Result |
|---|---|
| only one side changed it | that change is kept |
| both made the same change | nothing to do |
| both changed it differently | conflict |
| deleted on one side, used on the other (a tag, a property, a list...) | conflict |

- The tags of a cell are compared one by one: two people adding different tags to one cell is not a conflict. Neither is a
  rename and a new color of the same tag.
- **A conflict without a choice keeps the server's version.** The user chooses "mine" or "server", one by one or all at once.
- **Who annotates what is for the people to agree on**, as when several edit the same document (David, 2026-12-30). The merge only
  shows the conflicts, and there is no rule for several annotators.
- A send makes ordinary commits, in one group: it is checked like any write, and one undo removes it.
- What is lost: the separate steps made on the copy, their dates and their undo. The server sees the result, at the date of
  the send.

### The steps

1. The copy gets the server's current state.
2. It merges **locally**. The user sees the result and settles the conflicts there, with no time limit.
3. It writes a small file, `data-diff.db`: for each change, the value **expected** on the server, and the new one.
4. The server checks the expected values and writes, with no other write in between. If all are right, it applies
   everything. If not, it writes nothing and returns those that differ: back to 1, keeping the choices already made.
5. The copy takes the server's new state as its base. The old copy is kept until then.

- The server compares only **what the send touches**, not its sequence number: on a busy server, a send took 1.2 tries on
  average instead of 10.8 (at most 3 instead of 49).
- A change whose new value is already there counts as done, so the same file can be sent twice after a lost reply.

### Ids of the objects made on the copy

They need their own ids, as the server gives the same numbers to other objects. Before the send, the copy asks the server
for real ids (`reserve_ids`) and writes them in the diff file, so that a second send creates nothing twice.

| Local ids | |
|---|---|
| negative | clear, but `data.db` refuses them today, and the interface uses negative ids for things that are not stored |
| very large, from 10^12 | same idea, nothing to change in `data.db`: `reserve_ids` moves the counter once, on the copy. To check in the interface and the plugins |
| a range for each copy, kept on the server | no: the first large id received moves the server's own counter there |

### What can be done on the copy

Decided by David on 2026-12-30: **what builds the collection stays on the server; annotating and experimenting is done on the copy.**

| | Where |
|---|---|
| sources, folders, files, imported contents, new instances, importing values (CSV) | server only |
| properties, groups, tag lists, tags, values of cells (zones included) | copy, can be sent |
| subcontents (zones cut out as images) | copy, can be sent |
| vectors, maps, trees | copy, not sent (proposal) |

**Subcontents.** The hash of a subcontent is made of its parent's hash and its zone. So the same cut made by two people is the
same content: it is matched by hash, and the values of both are merged on it. If their `info` differ, the server's stays, as it never changes.
Its images are not sent: the server cuts them again from its original, at full quality. The copy cuts from its own
`media.db`, so the quality there depends on the large images it holds.

**Vectors, maps and trees.** They are not history and can be computed again. The server computes the vectors of new
subcontents if it has the plugin; if not, they would have to be sent. To keep a clustering, the user saves it as tags, which are sent.

**Choosing what to send (proposal).** An experiment is mostly thrown away, so not everything is sent: the user picks
the properties to send, and what they need comes with them (their lists, tags, and the subcontents that have a value). The rest stays on the
copy, still marked as not sent, and survives when the copy takes the server's new state.

What the server imported meanwhile comes with its new state: its new contents need their images from the server's
`media.db`, and their vectors.

Later, merging often in the background while online would also remove the latency: it is the same mechanism.

### What it would need

- `data.db`: nothing strictly. The server application must let no other write in during step 4. A crash in the
  middle leaves a part of the send, which sending again completes. Several commits in one transaction would avoid it.
- The server application: give a copy, receive a diff, know who sends it (the author is set by the server, not by the file).
- The interface: the list of conflicts.
- `project.db` is not copied: it holds the passwords. The user's tabs can be, with the new ids.
- A property with a writer is sent as a commit of that source: the server must decide if it trusts it.

### Limits

- No `erase` on the copy. On the server, an erased object counts as deleted. One danger: an instance id chosen by a user, erased,
  then used again for something else.
- A server restored from a backup can give the same ids to other objects. The copy must be able to tell and refuse: a random
  mark for each copy, stored in the server's `data.db`, would do it.
- A plugin run on both sides makes many conflicts: "all mine" or "all server" for a whole property is needed.
- Someone who has the copy has everything, the deleted objects and the history included.

### Other ideas

| Idea | Why not |
|---|---|
| Send the history of the copy, replayed after the server's | keeps every step, author and undo, but surprises: a cell set to 7 then back to 5 overrides the server's 9; deletes and lists win in silence |
| Order all the commits by date | changes the past of the server, and trusts the clocks |
| Every copy equal, without a server (CRDT) | needs unique random keys and other rules everywhere, for a case with a server |
| Write the local changes directly in `data-diff.db` | every read would have to join two files |
| The server merges, then asks for the choices | works, but the server must keep an unfinished merge, and others go on writing while the user decides |

### Measured

- Results other than expected, 420 random histories of annotations changed on both sides: 163 by replaying the history, 15 by net change.
  Those examined were all "deleted on one side, used on the other", now a conflict. 180 of these histories had compactions and
  erases on the server.
- The steps above: 600 sends, with lost replies and others writing: nothing lost or doubled. Only numbers and tags were tried.
- 150,000 images: `data.db` to download, 92 MB, 31 MB compressed. Net change of 10,000 tags added: found in 0.04 s, 43 KB.

Not tested: a real server and interface, subcontents, zones and weighted tags in the diff file, sending only some properties, millions of images, tabs, images and vectors.

### To decide then

Nothing here is decided. The second column is only a first idea.

| Question | First idea |
|---|---|
| Is everything sent, or does the user choose? | choose by property, so that experiments stay on the copy |
| Is it fine to lose the separate steps and dates of the copy? | yes: the server gets the result as one group of commits, which one undo removes |
| A tag, property or list deleted on the server but used on the copy | a conflict: bring it back, or drop the values. Open: for how long dropped values are kept |
| Vectors of new subcontents | computed again by the server; sent only if it does not have the plugin |
| Large or negative local ids | large: `data.db` refuses negative ids, and the interface uses them for things that are not stored |

## Computing the collection in the backend

Put aside on 2026-12-31. An optimisation, not in the scope of the current work: making the application run on the new databases.

**Goal:** the frontend no longer receives all the data. The backend filters, sorts and groups, and sends only what is shown.

Today the frontend downloads each column whole and computes in the browser. Measured on 1M synthetic images
([bench/collection](../bench/collection/README.md)): 157 MB for 7 columns, and 22 s for the full set of operations, against 0.35 s
with the Rust prototype.

The old design is in the git history: `git show 620512f3:opti/06-collection-manager.md`, and `07-slice-sending.md`. It was written
before the contracts, which win where they differ.
