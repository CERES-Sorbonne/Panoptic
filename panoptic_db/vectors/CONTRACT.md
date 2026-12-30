# vectors.db contract

What `vectors.db` is and does. If something is not here, it does not exist.
Nothing is added here or in the code without David's approval. Every rule needed is here, in as few words as possible.

## 1. What it stores

Contents placed in a space: vectors, and the maps and trees computed from them.

| Object | What it is |
|---|---|
| vector type | where the vectors come from: a source (a text given by the caller) and its parameters. Its vectors all have the same size |
| vector | the float32 vector of one content for one vector type |
| map | a map or a tree: a kind and a name (texts given by the caller), some information (a JSON object), its arrays, and the vector type it was computed from, if any |
| array | a named list of numbers of a map, all `int32` or all `float32`. The core does not know what they mean |

A content is only a number given by the caller.

## 2. Rules

1. **Nothing here is history.** No commit, no undo. A write replaces what was there.
2. **A write with any invalid data is refused as a whole.** It then writes nothing. Values are checked, never converted.
   An id is a whole number from 1: a read refuses anything else too. Vectors, or a map, for a type that
   does not exist are refused. A map has at least one array.
3. **A vector type never changes.** Other parameters are a new type. **Its id is never given twice.**
4. **The size of the vectors of a type is that of the first ones**, for good. Another size is refused, and so is a vector
   with a value that is not a finite number.
5. **Deleting a type hides its vectors at once.** They stay in the file until `clean` removes them. Deleting one that is
   already deleted, or never existed, is accepted. Its maps stay.
6. **Every write gets the next sequence number**, so that any process can ask if something changed. Each type gives the
   number of its last write, and that of the last write that **replaced or removed** one of its vectors: what was computed
   from them before is then out of date. Read this second number before the vectors, or a change in
   between can be missed. A new vector doesn't change it. `clean` takes no number: it changes no read.
7. **A map never changes.** Computing it again makes a new one. Its id is never given twice, but two maps can have the same name.
   Removing a content leaves the maps as they are.
8. **A map says if it is out of date:** a vector of its type was replaced or removed since its vectors were read, or its type
   is deleted. For that, it is written with the sequence number read before its vectors. A map with no vector type never says it.
9. **Nothing is removed unless it is asked.** Removing a content removes all its vectors, those of deleted types included.
   Deleting a map that does not exist is accepted.
10. **The number of vectors of each type is stored**, and written in the same transaction as the vectors. No trigger.
11. **Only this code writes the file.**
12. **`vectors.db` reads no other file.**
13. **One connection is used by one thread at a time.** Any number of connections can read while one writes.

## 3. Operations

| Operation | Does |
|---|---|
| `add_type(source, params)` | a new vector type; returns its id |
| `delete_type(id)` | deletes a type and hides its vectors (rule 5) |
| `clean()` | maintenance: removes the vectors of deleted types and gives the free space back to the disk, that of deleted maps included, by rewriting the file. Every other write waits, and fails after 30 seconds. It needs free disk space, up to twice the size of the file. If another connection is in use, the space can come back later, at the latest when the last connection closed is one that can write |
| `put_vectors(type, vectors)` | writes vectors of one type, by content |
| `remove_contents(contents)` | removes the vectors of these contents, of every type |
| `add_map(kind, name, info, arrays, type, read_at)` | writes a map; returns its id. `type` and `read_at` go together, or are left out (rule 8) |
| `delete_map(id)` | deletes a map |

Reads: the sequence, the types (source, parameters, size and number of vectors, the two numbers of rule 6), the
vectors of a list of contents, every vector of a type, the contents that have a vector of a type, every content that has a
vector, the maps without their numbers, one array of a map.

## 4. Not in the core

Computing or comparing vectors, computing maps and trees, what a kind, an information or an array means, how many trees
are kept, choosing a default vector type, and sharing with another project. A file of another format is refused: converting it is a separate step.
