# vectors.db contract

What `vectors.db` is and does. If something is not here, it does not exist.
Nothing is added here or in the code without David's approval. Every rule needed is here, in as few words as possible.

## 1. What it stores

Vectors, and nothing else. What is computed from them, such as a map or a tree, is not in it.

| Object | What it is |
|---|---|
| vector type | where the vectors come from: a source (a text given by the caller) and its parameters. Its vectors all have the same size |
| vector | the float32 vector of one content for one vector type |

A content is only a number given by the caller.

## 2. Rules

1. **Nothing here is history.** No commit, no undo. A write replaces what was there.
2. **A write with any invalid data is refused as a whole.** It then writes nothing. Values are checked, never converted.
   An id is a whole number from 1: a read refuses anything else too. Vectors for a type that does not exist are refused.
3. **A vector type never changes.** Other parameters are a new type. **Its id is never given twice.**
4. **The size of the vectors of a type is that of the first ones**, for good. Another size is refused, and so is a vector
   with a value that is not a finite number.
5. **Deleting a type hides its vectors at once.** They stay in the file until `clean` removes them. Deleting one that is
   already deleted, or never existed, is accepted.
6. **Every write gets the next sequence number**, so that any process can ask if something changed. Each type gives the
   number of its last write, and that of the last write that **replaced or removed** one of its vectors: what was computed
   from them before is then out of date. Read this second number before the vectors, or a change in
   between can be missed. A new vector doesn't change it. `clean` takes no number: it changes no read.
7. **Nothing is removed unless it is asked.** Removing a content removes all its vectors, those of deleted types included.
8. **The number of vectors of each type is stored**, and written in the same transaction as the vectors. No trigger.
9. **Only this code writes the file.**
10. **`vectors.db` reads no other file.**
11. **One connection is used by one thread at a time.** Any number of connections can read while one writes.

## 3. Operations

| Operation | Does |
|---|---|
| `add_type(source, params)` | a new vector type; returns its id |
| `delete_type(id)` | deletes a type and hides its vectors (rule 5) |
| `clean()` | maintenance: removes the vectors of deleted types and gives the free space back to the disk, by rewriting the file. Every other write waits, and fails after 30 seconds. It needs free disk space, up to twice the size of the file. If another connection is in use, the space can come back later, at the latest when the last connection closed is one that can write |
| `put_vectors(type, vectors)` | writes vectors of one type, by content |
| `remove_contents(contents)` | removes the vectors of these contents, of every type |

Reads: the sequence, the types (source, parameters, size and number of vectors, the two numbers of rule 6), the
vectors of a list of contents, every vector of a type, the contents that have a vector of a type, every content that has a
vector.

## 4. Not in the core

Computing or comparing vectors, maps and trees, choosing a default vector type, and sharing with another
project. A file of an older format is refused: converting it is a separate step.
