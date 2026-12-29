"""Errors of the data.db writer, in their own module so the resolver can raise them too."""


class WriteError(ValueError):
    """A write refused before anything is written: unknown or dead entity, bad field, bad id."""


class ConflictError(WriteError):
    """A commit, undo or redo refused because its result would break the structure: a file in
    a dead folder, a folder under a dead parent or source, two rows on one unique key (a file
    location, a folder name, an instance key). Nothing is written."""


class NotFoundError(WriteError):
    """A write names rows that do not exist (never did, or were deleted). Nothing is written."""

    def __init__(self, what: str, ids):
        self.what, self.ids = what, list(ids)
        shown = ', '.join(str(i) for i in self.ids[:20]) + (', …' if len(self.ids) > 20 else '')
        super().__init__(f"{what} {shown} not found")


class ReadOnlyError(WriteError):
    """A write on a property that is computed, or declared read-only by its owner."""


class DeadContentError(WriteError):
    """A payload names by hash a content that is dead (deleted, its creation undone): only undo
    or redo brings it back, so the payload is refused before anything is written."""

    def __init__(self, hashes):
        self.hashes = sorted(bytes(h) for h in hashes)
        super().__init__("these pictures were deleted in Panoptic (only undo or redo brings them "
                         f"back): {', '.join(h.hex() for h in self.hashes)}")


class ContentHashTaken(WriteError):
    """`Create(CONTENTS, id, {'hash': h})` lost a race: another row holds `h` (a caller that
    registered the same new hash committed first). Resolve the payload again: the hash now names
    `holder_id`."""

    def __init__(self, content_hash: bytes, holder_id: int):
        self.hash = bytes(content_hash)
        self.holder_id = holder_id
        super().__init__(f"content hash {self.hash.hex()} is held by content {holder_id}")
